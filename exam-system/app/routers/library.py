import io
import mimetypes
import re
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.audit import log_audit
from app.auth import get_current_user
from app.database import get_db
from app.models import Course, Enrollment, LibraryBook, RoleEnum, StudentAccount, TeacherAccount, User

router = APIRouter(prefix="/library", tags=["Digital Library"])

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
UNIT_CHOICES: List[str] = [f"Unit {i}" for i in range(1, 15)]

CATEGORY_EXTENSIONS: Dict[str, set[str]] = {
    "book": {".pdf", ".epub", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".csv", ".txt"},
    "audio": {".mp3", ".wav", ".m4a", ".aac"},
    "video": {".mp4", ".webm", ".mov", ".ogg"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"},
}

ALL_ALLOWED_EXTENSIONS = {ext for exts in CATEGORY_EXTENSIONS.values() for ext in exts}
YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


class _UnitGroup(dict):
    """Dict subclass whose attribute access safely resolves 'items' to the list, not dict.items."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def parse_youtube_url(raw_url: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return (canonical_watch_url, video_id) if valid YouTube URL/ID, else (None, None)."""
    val = (raw_url or "").strip()
    if not val:
        return None, None

    if YOUTUBE_ID_RE.fullmatch(val):
        vid = val
        return f"https://www.youtube.com/watch?v={vid}", vid

    candidate = val if "://" in val else f"https://{val}"
    try:
        parsed = urllib.parse.urlparse(candidate)
    except Exception:
        return None, None

    host = (parsed.hostname or "").lower()
    if host.startswith("www.") or host.startswith("m."):
        host = host.split(".", 1)[1]

    vid: Optional[str] = None
    if host == "youtu.be":
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            vid = parts[0]
    elif host in {"youtube.com", "youtube-nocookie.com"}:
        qs = urllib.parse.parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            vid = qs["v"][0]
        else:
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2 and parts[0] in {"embed", "v", "shorts", "live"}:
                vid = parts[1]

    if vid and YOUTUBE_ID_RE.fullmatch(vid):
        return f"https://www.youtube.com/watch?v={vid}", vid

    return None, None


def _ensure_library_columns(db: Session) -> None:
    """Ensure library_books has all required columns across SQLite and PostgreSQL."""
    try:
        dialect = db.bind.dialect.name if db.bind is not None else ""
        if dialect == "sqlite":
            cols = [r[1] for r in db.execute(text("PRAGMA table_info(library_books)")).fetchall()]
            if "section" not in cols:
                db.execute(text("ALTER TABLE library_books ADD COLUMN section VARCHAR(100) NOT NULL DEFAULT 'ALL'"))
            if "unit" not in cols:
                db.execute(text("ALTER TABLE library_books ADD COLUMN unit VARCHAR(32) NOT NULL DEFAULT 'Unit 1'"))
            if "media_category" not in cols:
                db.execute(text("ALTER TABLE library_books ADD COLUMN media_category VARCHAR(32) NOT NULL DEFAULT 'book'"))
            if "mime_type" not in cols:
                db.execute(text("ALTER TABLE library_books ADD COLUMN mime_type VARCHAR(120) NOT NULL DEFAULT 'application/octet-stream'"))
            if "file_data" not in cols:
                db.execute(text("ALTER TABLE library_books ADD COLUMN file_data BLOB"))
            if "youtube_url" not in cols:
                db.execute(text("ALTER TABLE library_books ADD COLUMN youtube_url VARCHAR(500)"))
            if "youtube_video_id" not in cols:
                db.execute(text("ALTER TABLE library_books ADD COLUMN youtube_video_id VARCHAR(32)"))
            db.commit()
        else:
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS section VARCHAR(100) NOT NULL DEFAULT 'ALL'"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS unit VARCHAR(32) NOT NULL DEFAULT 'Unit 1'"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS media_category VARCHAR(32) NOT NULL DEFAULT 'book'"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS mime_type VARCHAR(120) NOT NULL DEFAULT 'application/octet-stream'"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS file_data BYTEA"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS youtube_url VARCHAR(500)"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS youtube_video_id VARCHAR(32)"))
            db.execute(text("ALTER TABLE library_books ALTER COLUMN file_path DROP NOT NULL"))
            db.commit()
    except Exception:
        db.rollback()


def _split_values(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    return [part.strip() for part in re.split(r"[,;\n]+", str(raw)) if part.strip()]


def _norm(val: Optional[str]) -> str:
    return " ".join(str(val or "").strip().lower().split())


def _normalize_unit(raw_unit: Optional[str], title: Optional[str] = None) -> str:
    for candidate in (raw_unit or "", title or ""):
        match = re.search(r"\bunit\s*(\d{1,2})\b", str(candidate), flags=re.IGNORECASE)
        if match:
            num = int(match.group(1))
            if 1 <= num <= 14:
                return f"Unit {num}"
    return "Unit 1"


def _unit_sort_key(unit_label: str) -> tuple[int, str]:
    match = re.fullmatch(r"Unit\s+(\d+)", str(unit_label or "").strip(), flags=re.IGNORECASE)
    if match:
        return (int(match.group(1)), unit_label)
    return (999, str(unit_label or ""))


def _detect_category(filename: str, requested_category: Optional[str]) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALL_ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported file type '{ext}'. Allowed formats: "
                "PDF, EPUB, DOC, DOCX, PPT, PPTX, XLS, XLSX, CSV, TXT, Audio (.mp3, .wav, .m4a, .aac), "
                "Video (.mp4, .webm, .mov, .ogg), and Images (.png, .jpg, .jpeg, .webp)."
            ),
        )
    req = (requested_category or "").strip().lower()
    if req in CATEGORY_EXTENSIONS and ext in CATEGORY_EXTENSIONS[req]:
        return req
    for cat, exts in CATEGORY_EXTENSIONS.items():
        if ext in exts:
            return cat
    return "book"


def _teacher_registered_sections(user: User) -> List[str]:
    secs: List[str] = []
    for part in _split_values(getattr(user, "section", None)):
        cleaned = " ".join(str(part).strip().split())
        low = cleaned.lower().replace("section", "").strip()
        if low.isdigit() and 1 <= int(low) <= 10:
            label = f"Section {int(low)}"
            if label not in secs:
                secs.append(label)
        elif cleaned and cleaned not in secs:
            secs.append(cleaned)
    return secs or ["Section 1", "Section 2"]


def _teacher_subjects(db: Session, teacher: User) -> List[str]:
    subjects: List[str] = []
    t_rec = db.query(TeacherAccount).filter(TeacherAccount.id == teacher.id).first()
    raw_candidates = [
        getattr(t_rec, "subjects", None) if t_rec else None,
        getattr(t_rec, "subject", None) if t_rec else None,
        getattr(teacher, "subject", None),
    ]
    for raw in raw_candidates:
        for s in _split_values(raw):
            if s not in subjects:
                subjects.append(s)

    courses = db.query(Course).filter(Course.instructor_id == teacher.id).all()
    for c in courses:
        if c.title and c.title.strip() not in subjects:
            subjects.append(c.title.strip())

    if not subjects:
        subjects = ["Geography", "History", "Economics", "Mathematics", "English", "Biology", "Physics", "Chemistry"]
    return subjects


def _norm_grade_token(val: Optional[str]) -> str:
    cleaned = _norm(val)
    if cleaned.startswith("grade "):
        cleaned = cleaned[6:].strip()
    return cleaned


def _grade_matches(student_grade_raw: Optional[str], item_grade_raw: Optional[str]) -> bool:
    """Match student grade against material grade level (supports stream suffixes & number matching)."""
    item_grade = _norm_grade_token(item_grade_raw)
    if not item_grade or item_grade in {"all", "all grades"}:
        return True

    st_grades = {_norm_grade_token(g) for g in _split_values(student_grade_raw) if _norm_grade_token(g)}
    if not st_grades:
        return True

    item_num_m = re.match(r"^(\d+)", item_grade)
    item_num = item_num_m.group(1) if item_num_m else ""

    for sg in st_grades:
        if item_grade == sg or item_grade in sg or sg in item_grade:
            return True
        sg_num_m = re.match(r"^(\d+)", sg)
        sg_num = sg_num_m.group(1) if sg_num_m else ""
        if item_num and sg_num and item_num == sg_num:
            item_is_nat = "natural" in item_grade
            item_is_soc = "social" in item_grade
            sg_is_nat = "natural" in sg
            sg_is_soc = "social" in sg
            if (item_is_nat and sg_is_soc) or (item_is_soc and sg_is_nat):
                continue
            return True
    return False


def _student_subjects(db: Session, student: User) -> List[str]:
    subjects: List[str] = []
    s_rec = db.query(StudentAccount).filter(StudentAccount.id == student.id).first()
    if s_rec and getattr(s_rec, "enrolled_subjects", None):
        for s in _split_values(s_rec.enrolled_subjects):
            if s not in subjects:
                subjects.append(s)

    enrollments = db.query(Enrollment).filter(Enrollment.student_id == student.id).all()
    for enr in enrollments:
        if enr.course and enr.course.title:
            title = enr.course.title.strip()
            if title not in subjects:
                subjects.append(title)

    st_grades = {_norm_grade_token(g) for g in _split_values(student.grade_level) if _norm_grade_token(g)}
    if st_grades:
        all_courses = db.query(Course).all()
        for c in all_courses:
            if c.title and _norm_grade_token(c.grade_level) in st_grades:
                title = c.title.strip()
                if title not in subjects:
                    subjects.append(title)

    for book_subj, in db.query(LibraryBook.subject).distinct().all():
        if book_subj and book_subj.strip() and book_subj.strip() not in subjects:
            subjects.append(book_subj.strip())

    return subjects


def _student_can_access_item(student: User, enrolled_subjects: List[str], item: LibraryBook) -> bool:
    """Enforce grade level and subject access for students (materials are grade-wide across all sections)."""
    if not _grade_matches(getattr(student, "grade_level", None), getattr(item, "grade_level", None)):
        return False

    if enrolled_subjects:
        item_subj = _norm(item.subject)
        if item_subj and not any(_norm(s) == item_subj for s in enrolled_subjects):
            return False

    return True


def display_label_for(category: str) -> str:
    labels = {
        "book": "Book / Doc",
        "audio": "Audio",
        "video": "Video",
        "image": "Image",
    }
    return labels.get((category or "book").lower(), "Resource")


def _serialize_item(item: LibraryBook) -> Dict[str, Any]:
    unit_val = _normalize_unit(getattr(item, "unit", "Unit 1"), item.title)
    _, parsed_vid = parse_youtube_url(getattr(item, "youtube_video_id", None) or getattr(item, "youtube_url", None))
    is_yt = bool(parsed_vid)
    yt_embed = f"https://www.youtube-nocookie.com/embed/{parsed_vid}?rel=0&modestbranding=1&iv_load_policy=3" if parsed_vid else None
    has_db_blob = bool(getattr(item, "file_data", None))

    ext = Path(item.original_filename or "").suffix.lower()
    raw_cat = (item.media_category or "book").lower()
    if is_yt:
        display_category = "audio" if raw_cat == "audio" else "video"
    else:
        if ext in CATEGORY_EXTENSIONS["audio"]:
            display_category = "audio"
        elif ext in CATEGORY_EXTENSIONS["video"]:
            display_category = "video"
        elif ext in CATEGORY_EXTENSIONS["image"]:
            display_category = "image"
        else:
            display_category = raw_cat or "book"

    if is_yt:
        display_label = "YouTube Audio" if display_category == "audio" else "YouTube Video"
    else:
        display_label = display_label_for(display_category)

    stream_url = f"/library/file/{item.id}?inline=1"
    download_url = f"/library/file/{item.id}?download=1" if has_db_blob else f"/teacher/library/{item.id}/download"

    return {
        "id": item.id,
        "title": item.title,
        "subject": item.subject,
        "grade_level": item.grade_level,
        "section": "All Sections",
        "unit": unit_val,
        "media_category": display_category,
        "category_label": display_label,
        "description": item.description or "",
        "is_external_stream": is_yt,
        "youtube_url": getattr(item, "youtube_url", None) or (f"https://www.youtube.com/watch?v={parsed_vid}" if parsed_vid else ""),
        "youtube_video_id": parsed_vid or "",
        "embed_url": yt_embed,
        "original_filename": item.original_filename or ("YouTube Media" if is_yt else "resource"),
        "file_ext": ext,
        "mime_type": item.mime_type or ("video/mp4" if is_yt else "application/octet-stream"),
        "file_size_bytes": item.file_size_bytes or 0,
        "teacher_name": item.teacher.full_name if item.teacher else "Teacher",
        "created_at": item.created_at.strftime("%Y-%m-%d %H:%M") if item.created_at else "",
        "view_url": f"/library/watch/{item.id}" if is_yt else stream_url,
        "stream_url": stream_url,
        "watch_url": f"/library/watch/{item.id}" if is_yt else stream_url,
        "download_url": download_url,
    }


def _group_by_subject_and_unit(
    serialized_items: List[Dict[str, Any]],
    subjects_order: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    subject_map: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}

    for s in subjects_order or []:
        clean_s = s.strip()
        if clean_s and clean_s not in subject_map:
            subject_map[clean_s] = {}

    for item in serialized_items:
        subj = (item.get("subject") or "General").strip() or "General"
        unit_label = _normalize_unit(item.get("unit"), item.get("title"))
        subject_map.setdefault(subj, {})
        subject_map[subj].setdefault(unit_label, [])
        subject_map[subj][unit_label].append(item)

    grouped: List[Dict[str, Any]] = []
    for subj, units_dict in subject_map.items():
        sorted_units = []
        for u_name in sorted(units_dict.keys(), key=_unit_sort_key):
            u_items = units_dict[u_name]
            sorted_units.append(
                _UnitGroup(
                    unit=u_name,
                    items=u_items,
                    count=len(u_items),
                )
            )
        grouped.append({
            "subject": subj,
            "units": sorted_units,
            "total_items": sum(u["count"] for u in sorted_units),
        })
    return grouped


@router.get("", response_class=HTMLResponse)
async def library_page(
    request: Request,
    category: Optional[str] = None,
    subject: Optional[str] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ensure_library_columns(db)
    is_teacher = user.role in (RoleEnum.TEACHER, RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN)

    if is_teacher:
        allowed_subjects = _teacher_subjects(db, user)
        grades = _split_values(user.grade_level) or [
            "Grade 9", "Grade 10", "Grade 11 Natural Science", "Grade 11 Social Science",
            "Grade 12 Natural Science", "Grade 12 Social Science",
        ]
        sections = _teacher_registered_sections(user)
        query = db.query(LibraryBook)
        if user.role == RoleEnum.TEACHER:
            query = query.filter(LibraryBook.teacher_id == user.id)
        if category and category in CATEGORY_EXTENSIONS:
            query = query.filter(LibraryBook.media_category == category)
        if subject:
            query = query.filter(LibraryBook.subject == subject)
        items = query.order_by(LibraryBook.created_at.desc()).all()
    else:
        allowed_subjects = _student_subjects(db, user)
        grades = _split_values(user.grade_level)
        sections = _split_values(user.section)
        raw_items = db.query(LibraryBook).order_by(LibraryBook.created_at.desc()).all()
        items = [it for it in raw_items if _student_can_access_item(user, allowed_subjects, it)]
        if category and category in CATEGORY_EXTENSIONS:
            items = [it for it in items if it.media_category == category]
        if subject:
            items = [it for it in items if _norm(it.subject) == _norm(subject)]

    serialized = [_serialize_item(it) for it in items]
    subject_groups = _group_by_subject_and_unit(serialized, allowed_subjects)

    return templates.TemplateResponse(
        request=request,
        name="library.html",
        context={
            "user": user,
            "is_teacher": is_teacher,
            "allowed_subjects": allowed_subjects,
            "grades": grades,
            "sections": sections,
            "teacher_sections": sections,
            "units": UNIT_CHOICES,
            "items": serialized,
            "subject_groups": subject_groups,
            "active_category": category or "all",
            "active_subject": subject or "",
        },
    )


@router.post("/upload")
async def upload_library_resource(
    request: Request,
    title: str = Form(...),
    subject: str = Form(...),
    grade_level: str = Form(...),
    section: str = Form("ALL"),
    unit: str = Form("Unit 1"),
    media_category: str = Form("book"),
    description: str = Form(""),
    use_youtube: Optional[bool] = Form(False),
    youtube_url: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role not in (RoleEnum.TEACHER, RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN):
        raise HTTPException(status_code=403, detail="Only teachers can upload library resources.")

    _ensure_library_columns(db)

    clean_title = title.strip()
    clean_subject = subject.strip()
    clean_grade = grade_level.strip()
    clean_section = "ALL"
    clean_unit = _normalize_unit(unit, clean_title)

    if not clean_title or not clean_subject or not clean_grade:
        raise HTTPException(status_code=400, detail="Title, grade level, subject, and unit are required.")

    req_cat = (media_category or "book").strip().lower()
    if use_youtube:
        if req_cat not in {"audio", "video"}:
            raise HTTPException(status_code=400, detail="YouTube Link is only available for YouTube Video or YouTube Audio.")
        canonical_yt, yt_vid = parse_youtube_url(youtube_url)
        if not canonical_yt or not yt_vid:
            raise HTTPException(status_code=400, detail="Please enter a valid YouTube URL.")

        record = LibraryBook(
            teacher_id=user.id,
            title=clean_title,
            subject=clean_subject,
            grade_level=clean_grade,
            section=clean_section,
            unit=clean_unit,
            media_category=req_cat,
            description=description.strip() or None,
            youtube_url=canonical_yt,
            youtube_video_id=yt_vid,
            file_path=None,
            original_filename=f"{clean_title} ({'YouTube Audio' if req_cat == 'audio' else 'YouTube Video'})",
            mime_type="video/mp4" if req_cat == "video" else "audio/mpeg",
            file_size_bytes=0,
            file_data=None,
        )
        db.add(record)
        db.commit()
        db.refresh(record)

        log_audit(
            db, "LIBRARY_ITEM_UPLOADED", user=user, request=request,
            target_type="library_book", target_id=str(record.id),
            details={
                "title": clean_title,
                "subject": clean_subject,
                "grade_level": clean_grade,
                "section": clean_section,
                "unit": clean_unit,
                "media_category": req_cat,
            },
        )
        return JSONResponse({"ok": True, "item": _serialize_item(record)})

    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="Please choose a file to upload or check YouTube Link Audio/Video.")

    orig_name = Path(file.filename or "resource").name
    detected_cat = _detect_category(orig_name, media_category)

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds the 50 MB upload limit.")

    guessed_mime, _ = mimetypes.guess_type(orig_name)
    mime_type = file.content_type or guessed_mime or "application/octet-stream"

    record = LibraryBook(
        teacher_id=user.id,
        title=clean_title,
        subject=clean_subject,
        grade_level=clean_grade,
        section=clean_section,
        unit=clean_unit,
        media_category=detected_cat,
        description=description.strip() or None,
        youtube_url=None,
        youtube_video_id=None,
        file_path=None,
        original_filename=orig_name,
        mime_type=mime_type,
        file_size_bytes=len(data),
        file_data=data,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    log_audit(
        db, "LIBRARY_ITEM_UPLOADED", user=user, request=request,
        target_type="library_book", target_id=str(record.id),
        details={
            "title": clean_title,
            "subject": clean_subject,
            "grade_level": clean_grade,
            "section": clean_section,
            "unit": clean_unit,
            "filename": orig_name,
        },
    )

    return JSONResponse({"ok": True, "item": _serialize_item(record)})


async def _render_youtube_player(
    book_id: str,
    request: Request,
    user: User,
    db: Session,
) -> HTMLResponse:
    _ensure_library_columns(db)
    item = db.query(LibraryBook).filter(LibraryBook.id == book_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Library item not found.")

    _, vid = parse_youtube_url(getattr(item, "youtube_video_id", None) or getattr(item, "youtube_url", None))
    if not vid:
        return RedirectResponse(url=f"/library/file/{item.id}?inline=1")

    is_teacher = user.role in (RoleEnum.TEACHER, RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN)
    if not is_teacher:
        enrolled_subjects = _student_subjects(db, user)
        if not _student_can_access_item(user, enrolled_subjects, item):
            raise HTTPException(status_code=403, detail="Not authorized for this grade or subject.")

    log_audit(
        db, "LIBRARY_ITEM_VIEWED", user=user, request=request,
        target_type="library_book", target_id=str(item.id),
        details={"title": item.title, "subject": item.subject},
    )

    embed_url = f"https://www.youtube-nocookie.com/embed/{vid}?rel=0&modestbranding=1&iv_load_policy=3"
    safe_title = item.title.replace("<", "&lt;").replace(">", "&gt;")
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
  <style>
    * {{ box-sizing: border-box; }}
    html, body {{ margin: 0; padding: 0; width: 100%; height: 100%; background: #090d16; overflow: hidden; }}
    iframe {{ display: block; width: 100%; height: 100%; border: 0; }}
  </style>
</head>
<body>
  <iframe
    src="{embed_url}"
    title="{safe_title}"
    allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share; fullscreen"
    allowfullscreen>
  </iframe>
</body>
</html>"""
    return HTMLResponse(content=html)


@router.get("/watch/{book_id}", response_class=HTMLResponse)
async def watch_library_youtube_item(
    book_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return await _render_youtube_player(book_id=book_id, request=request, user=user, db=db)


@router.get("/embed/{book_id}", response_class=HTMLResponse)
async def embed_library_youtube_item(
    book_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return await _render_youtube_player(book_id=book_id, request=request, user=user, db=db)


def _parse_range_header(range_header: Optional[str], total_size: int) -> Optional[Tuple[int, int]]:
    if not range_header or total_size <= 0:
        return None
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip(), flags=re.IGNORECASE)
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return None
    if not start_s:
        length = int(end_s)
        if length <= 0:
            return None
        start = max(0, total_size - length)
        end = total_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else total_size - 1
        if start >= total_size:
            return None
        end = min(end, total_size - 1)
    if start > end:
        return None
    return start, end


@router.get("/file/{book_id}")
async def serve_library_file(
    book_id: str,
    request: Request,
    inline: int = 0,
    download: int = 0,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ensure_library_columns(db)
    item = db.query(LibraryBook).filter(LibraryBook.id == book_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Library file not found.")

    _, vid = parse_youtube_url(getattr(item, "youtube_video_id", None) or getattr(item, "youtube_url", None))
    if vid:
        return RedirectResponse(url=f"/library/watch/{item.id}")

    file_bytes = getattr(item, "file_data", None)
    if not file_bytes and getattr(item, "file_path", None):
        disk_path = Path(item.file_path)
        if not disk_path.is_absolute():
            disk_path = BASE_DIR / disk_path
        if disk_path.is_file():
            file_bytes = disk_path.read_bytes()

    if not file_bytes:
        raise HTTPException(status_code=404, detail="Library file not found in database.")

    is_teacher = user.role in (RoleEnum.TEACHER, RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN)
    if not is_teacher:
        enrolled_subjects = _student_subjects(db, user)
        if not _student_can_access_item(user, enrolled_subjects, item):
            raise HTTPException(status_code=403, detail="Not authorized for this grade or subject.")

    ext = Path(item.original_filename or "").suffix.lower()
    inline_native_exts = {
        ".pdf", ".txt", ".csv", ".md", ".json", ".log",
        ".mp3", ".wav", ".m4a", ".aac",
        ".mp4", ".webm", ".mov", ".ogg",
        ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
    }
    is_download = bool(download) or (not inline and ext not in inline_native_exts)
    disposition = "attachment" if is_download else "inline"
    safe_filename = re.sub(r"[^A-Za-z0-9._ -]+", "_", item.original_filename or "resource")

    guessed_mime, _ = mimetypes.guess_type(item.original_filename or "")
    media_type = item.mime_type if (item.mime_type and item.mime_type != "application/octet-stream") else (guessed_mime or "application/octet-stream")
    if ext in {".txt", ".csv", ".md", ".json", ".log"} and media_type == "application/octet-stream":
        media_type = "text/plain; charset=utf-8"

    total_len = len(file_bytes)
    range_tuple = _parse_range_header(request.headers.get("range"), total_len)

    if not range_tuple:
        log_audit(
            db,
            "LIBRARY_ITEM_DOWNLOADED" if is_download else "LIBRARY_ITEM_VIEWED",
            user=user,
            request=request,
            target_type="library_book",
            target_id=str(item.id),
            details={"title": item.title, "filename": item.original_filename, "subject": item.subject},
        )

    if range_tuple:
        start, end = range_tuple
        chunk = file_bytes[start : end + 1]
        return Response(
            content=chunk,
            status_code=206,
            media_type=media_type,
            headers={
                "Content-Range": f"bytes {start}-{end}/{total_len}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(chunk)),
                "Content-Disposition": f'{disposition}; filename="{safe_filename}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    return StreamingResponse(
        io.BytesIO(file_bytes),
        media_type=media_type,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Length": str(total_len),
            "Content-Disposition": f'{disposition}; filename="{safe_filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{book_id}")
async def delete_library_file(
    book_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = db.query(LibraryBook).filter(LibraryBook.id == book_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found.")

    if user.role == RoleEnum.TEACHER and item.teacher_id != user.id:
        raise HTTPException(status_code=403, detail="You can only delete your own uploads.")
    elif user.role not in (RoleEnum.TEACHER, RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN):
        raise HTTPException(status_code=403, detail="Not permitted.")

    deleted_title = item.title
    deleted_subj = item.subject
    db.delete(item)
    db.commit()

    log_audit(
        db, "LIBRARY_ITEM_DELETED", user=user, request=request,
        target_type="library_book", target_id=str(book_id),
        details={"title": deleted_title, "subject": deleted_subj},
    )

    return JSONResponse({"ok": True})
