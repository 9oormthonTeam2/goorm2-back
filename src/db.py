import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from dotenv import load_dotenv

load_dotenv()

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,  # 핵심! 쿼리 실행 전에 연결이 살아있는지 노크해 봅니다. (죽었으면 알아서 새 연결을 팝니다)
    pool_recycle=300)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
