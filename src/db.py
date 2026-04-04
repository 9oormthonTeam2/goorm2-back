import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL") 

# 2. 그다음에 엔진을 만듭니다.
engine = create_engine(
    DATABASE_URL,        # 위에서 만든 변수 이름을 그대로 씁니다.
    pool_pre_ping=True,  # 핑 테스트
    pool_recycle=300     # 5분마다 연결 초기화
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
