(function () {
    const THEME_KEY = "smartexam_theme_pref";
    const LAYOUT_KEY = "smartexam_layout_pref";
    const ALLOWED_THEMES = new Set(["default", "dark", "emerald", "contrast"]);
    const ALLOWED_LAYOUTS = new Set(["comfortable", "compact", "expanded-rail"]);

    function cleanTheme(val) {
        const v = String(val || "").trim().toLowerCase();
        return ALLOWED_THEMES.has(v) ? v : "default";
    }

    function cleanLayout(val) {
        const v = String(val || "").trim().toLowerCase();
        return ALLOWED_LAYOUTS.has(v) ? v : "comfortable";
    }

    function injectGlobalStyles() {
        if (document.getElementById("smartexamAppearanceStyle")) return;
        const style = document.createElement("style");
        style.id = "smartexamAppearanceStyle";
        style.textContent = `
            body.portal-theme-dark {
                background-color: #0b1120 !important;
                color: #e2e8f0 !important;
            }
            body.portal-theme-dark .bg-white {
                background-color: #111827 !important;
                color: #f1f5f9 !important;
                border-color: #1e293b !important;
            }
            body.portal-theme-dark .bg-slate-50 {
                background-color: #0f172a !important;
            }
            body.portal-theme-dark .text-slate-800,
            body.portal-theme-dark .text-slate-700 {
                color: #e2e8f0 !important;
            }
            body.portal-theme-dark .text-slate-600,
            body.portal-theme-dark .text-slate-500 {
                color: #94a3b8 !important;
            }
            body.portal-theme-dark .border-slate-200,
            body.portal-theme-dark .border-slate-100 {
                border-color: #1e293b !important;
            }
            body.portal-theme-dark input,
            body.portal-theme-dark select,
            body.portal-theme-dark textarea {
                background-color: #0b1120 !important;
                color: #f8fafc !important;
                border-color: #334155 !important;
            }

            body.portal-theme-emerald header {
                background-color: #065f46 !important;
            }
            body.portal-theme-emerald .qa-icon-anim {
                filter: saturate(1.25);
            }

            body.portal-theme-contrast header {
                background-color: #000000 !important;
            }
            body.portal-theme-contrast .qa-icon-anim,
            body.portal-theme-contrast i.fa-solid,
            body.portal-theme-contrast i.fa-regular {
                filter: contrast(1.4) brightness(1.15);
            }

            body.portal-layout-compact main {
                padding-top: 0.65rem !important;
                padding-bottom: 0.65rem !important;
            }
            body.portal-layout-compact main .p-8 {
                padding: 1.25rem !important;
            }
            body.portal-layout-compact main .p-6 {
                padding: 1rem !important;
            }
            body.portal-layout-compact .qa-icon-anim {
                transform: scale(0.9);
            }
        `;
        (document.head || document.documentElement).appendChild(style);
    }

    function syncPickerButtons(theme, layout) {
        document.querySelectorAll(".appr-t-btn").forEach((btn) => {
            const active = btn.dataset.apprTheme === theme;
            btn.classList.toggle("ring-2", active);
            btn.classList.toggle("ring-sky-600", active);
        });
        document.querySelectorAll(".appr-l-btn").forEach((btn) => {
            const active = btn.dataset.apprLayout === layout;
            btn.classList.toggle("ring-2", active);
            btn.classList.toggle("ring-sky-600", active);
        });
    }

    window.applyPortalAppearance = function (theme, layout, persistBackend) {
        injectGlobalStyles();
        const body = document.body;
        if (!body) return;

        const serverTheme = body.dataset ? body.dataset.serverTheme : "";
        const serverLayout = body.dataset ? body.dataset.serverLayout : "";

        const t = cleanTheme(theme || localStorage.getItem(THEME_KEY) || serverTheme || "default");
        const l = cleanLayout(layout || localStorage.getItem(LAYOUT_KEY) || serverLayout || "comfortable");

        localStorage.setItem(THEME_KEY, t);
        localStorage.setItem(LAYOUT_KEY, l);

        body.classList.remove(
            "portal-theme-dark",
            "portal-theme-emerald",
            "portal-theme-contrast",
            "portal-layout-compact"
        );
        if (t === "dark") body.classList.add("portal-theme-dark");
        if (t === "emerald") body.classList.add("portal-theme-emerald");
        if (t === "contrast") body.classList.add("portal-theme-contrast");
        if (l === "compact") body.classList.add("portal-layout-compact");

        if (typeof window.setQuickAccessExpanded === "function") {
            window.setQuickAccessExpanded(l === "expanded-rail");
        }

        syncPickerButtons(t, l);

        if (persistBackend) {
            fetch("/auth/appearance", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ theme: t, layout: l })
            }).catch(() => {});
        }
    };

    window.setAppearanceTheme = function (theme) {
        const curLayout = localStorage.getItem(LAYOUT_KEY) || (document.body && document.body.dataset.serverLayout) || "comfortable";
        window.applyPortalAppearance(theme, curLayout, true);
    };

    window.setAppearanceLayout = function (layout) {
        const curTheme = localStorage.getItem(THEME_KEY) || (document.body && document.body.dataset.serverTheme) || "default";
        window.applyPortalAppearance(curTheme, layout, true);
    };

    window.openAppearanceModal = function (ev) {
        if (ev) ev.stopPropagation();
        window.applyPortalAppearance(null, null, false);
        const modal = document.getElementById("appearanceModal");
        if (modal) {
            modal.classList.remove("hidden");
            modal.classList.add("flex");
        }
    };

    window.closeAppearanceModal = function () {
        const modal = document.getElementById("appearanceModal");
        if (modal) {
            modal.classList.add("hidden");
            modal.classList.remove("flex");
        }
    };

    injectGlobalStyles();
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", function () {
            window.applyPortalAppearance(null, null, false);
        });
    } else {
        window.applyPortalAppearance(null, null, false);
    }
})();