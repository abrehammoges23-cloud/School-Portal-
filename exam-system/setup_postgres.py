import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

def setup():
    try:
        conn = psycopg2.connect(
            dbname="postgres",
            user="postgres",
            password="abreham@12",
            host="localhost",
            port=5432
        )
        conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        cursor = conn.cursor()
        
        cursor.execute("SELECT 1 FROM pg_database WHERE datname = 'smartexam_db'")
        exists = cursor.fetchone()
        if not exists:
            cursor.execute("CREATE DATABASE smartexam_db WITH OWNER = postgres ENCODING = 'UTF8'")
            print("Database 'smartexam_db' created successfully!")
        else:
            print("Database 'smartexam_db' already exists.")
            
        cursor.close()
        conn.close()
        return True
    except Exception as e:
        print("Error connecting to PostgreSQL:", e)
        return False

if __name__ == "__main__":
    setup()
