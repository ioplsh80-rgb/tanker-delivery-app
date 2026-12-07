"""
초기 데이터 생성 스크립트
실행: python init_db.py
"""
import models
from database import SessionLocal, engine
from routers.auth import get_password_hash
from sqlalchemy import text

# 테이블 생성
models.Base.metadata.create_all(bind=engine)

# ── DB 컬럼 마이그레이션 (새 컬럼이 없으면 추가) ──────────────────
print("DB 마이그레이션 확인 중...")
migrations = [
    # users 테이블
    ("users", "department",         "VARCHAR(100)"),
    ("users", "email",              "VARCHAR(200)"),
    ("users", "phone",              "VARCHAR(50)"),
    ("users", "can_create_delivery","BOOLEAN DEFAULT FALSE"),
    ("users", "can_assign_vehicle", "BOOLEAN DEFAULT FALSE"),
    ("users", "vehicle_id",         "INTEGER"),
    ("users", "vehicle_number",     "VARCHAR(20)"),
    ("users", "vehicle_type",       "VARCHAR(50)"),
    ("users", "token_valid_from",   "TIMESTAMP"),
    ("users", "push_enabled",       "BOOLEAN DEFAULT TRUE"),
    # companies 테이블
    ("companies", "contact_name",   "VARCHAR(100)"),
    ("companies", "contact_email",  "VARCHAR(200)"),
    ("companies", "contact_phone",  "VARCHAR(50)"),
    # deliveries 테이블
    ("deliveries", "delivery_type", "VARCHAR(10) DEFAULT '출하'"),
    ("deliveries", "driving_time",  "VARCHAR(5)"),
    ("deliveries", "unloaded_time", "VARCHAR(5)"),
    ("deliveries", "is_deleted",    "BOOLEAN DEFAULT FALSE"),
    ("deliveries", "work_start_time", "VARCHAR(5)"),
    ("deliveries", "weighed_time",  "VARCHAR(5)"),
    ("deliveries", "assigned_by",   "INTEGER"),
    ("deliveries", "kakao_room",    "VARCHAR(20)"),
    ("delivery_notice_acks", "stage", "VARCHAR(10)"),
    # stage_notices 테이블
    ("stage_notices", "delivery_type", "VARCHAR(10) DEFAULT '출하'"),
    # delivery_photos 테이블
    ("delivery_photos", "drive_file_id", "VARCHAR(200)"),
    ("delivery_photos", "batch_no",      "INTEGER DEFAULT 1"),
    ("delivery_photos", "drive_renamed", "BOOLEAN DEFAULT FALSE"),
    ("delivery_messages", "drive_renamed", "BOOLEAN DEFAULT FALSE"),
]

with engine.connect() as conn:
    db_url = str(engine.url)
    is_pg = db_url.startswith("postgresql")
    for table, column, col_type in migrations:
        try:
            if is_pg:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {col_type}"))
            else:
                # SQLite: IF NOT EXISTS 미지원, 오류 무시
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
            conn.commit()
        except Exception:
            conn.rollback()
print("✅ 마이그레이션 완료")

# ── 배송 단계 개편: 구 상태값(driving) → 새 통합 흐름으로 변환 (1회성, 멱등) ──
with engine.connect() as conn:
    try:
        # 출하의 운행중(상차 후)은 '상차'로, 입하의 운행중(상차 전)은 '업무시작'으로
        conn.execute(text("UPDATE deliveries SET status='loaded' WHERE status='driving' AND delivery_type='출하'"))
        conn.execute(text("UPDATE deliveries SET status='start' WHERE status='driving' AND delivery_type!='출하'"))
        conn.commit()
        print("✅ 배송 단계 상태값 변환 완료")
    except Exception as e:
        conn.rollback()
        print(f"⚠️ 상태값 변환 건너뜀: {e}")

# ── 안전 유의사항 출하/입하 분리 (1회성, 멱등) ────────────────
# 예전에는 출하·입하 구분 없이 상차/하차 두 갈래뿐이었다. 컬럼을 더하면
# 기존 것은 전부 '출하'가 되므로, 같은 내용을 '입하'에도 복사해 두어야
# 입하 배송에서 유의사항이 통째로 사라지는 일을 막는다.
# 이미 입하 것이 하나라도 있으면 손대지 않는다(두 번 복사 방지).
with engine.connect() as conn:
    try:
        conn.execute(text("UPDATE stage_notices SET delivery_type='출하' WHERE delivery_type IS NULL OR delivery_type=''"))
        conn.commit()
        already = conn.execute(text("SELECT COUNT(*) FROM stage_notices WHERE delivery_type='입하'")).scalar()
        if already:
            print(f"ℹ️  안전 유의사항 입하 항목이 이미 {already}건 있어 복사를 건너뜁니다.")
        else:
            conn.execute(text(
                "INSERT INTO stage_notices (stage, delivery_type, content, drive_file_id, order_num, created_at) "
                "SELECT stage, '입하', content, drive_file_id, order_num, created_at "
                "FROM stage_notices WHERE delivery_type='출하'"))
            conn.commit()
            n = conn.execute(text("SELECT COUNT(*) FROM stage_notices WHERE delivery_type='입하'")).scalar()
            print(f"✅ 안전 유의사항을 입하에도 복사 완료 ({n}건)")
    except Exception as e:
        conn.rollback()
        print(f"⚠️ 안전 유의사항 출하/입하 분리 건너뜀: {e}")

# ── 알림 발송 기록 정리 (오래된 것 삭제) ──────────────────
# 기기 한 대에 한 줄씩 쌓이므로 오래 두면 계속 늘어난다. 90일이면 충분하다.
with engine.connect() as conn:
    try:
        conn.execute(text(
            "DELETE FROM push_logs WHERE created_at < CURRENT_TIMESTAMP - INTERVAL '90 days'"
            if str(engine.url).startswith("postgresql")
            else "DELETE FROM push_logs WHERE created_at < datetime('now', '-90 days')"))
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"⚠️ 알림 기록 정리 건너뜀: {e}")

db = SessionLocal()

# ── 사용자 ──────────────────────────────────────────────
if db.query(models.User).count() == 0:
    print("초기 사용자 데이터를 생성합니다...")
    seed_users = [
        # 슈퍼관리자 1명 (모든 권한)
        {"name": "슈퍼관리자", "username": "superadmin", "password": "Super1234!", "role": "superadmin",
         "can_create_delivery": True, "can_assign_vehicle": True},
        # 관리자 15명 (두 권한 모두 부여)
        *[
            {"name": f"관리자{i:02d}", "username": f"admin{i:02d}",
             "password": "Admin1234!", "role": "admin",
             "can_create_delivery": True, "can_assign_vehicle": True}
            for i in range(1, 16)
        ],
        # 기사는 '기사 관리' 탭에서 별도 추가 (seed 데이터 없음)
    ]
    for u in seed_users:
        db.add(models.User(
            name=u["name"],
            username=u["username"],
            password_hash=get_password_hash(u["password"]),
            role=u["role"],
            can_create_delivery=u.get("can_create_delivery", False),
            can_assign_vehicle=u.get("can_assign_vehicle", False),
        ))
    db.commit()
    print(f"  사용자 {len(seed_users)}명 생성 완료")
    print("   슈퍼관리자: superadmin / 비밀번호: Super1234!")
    print("   관리자: admin01~admin15 / 비밀번호: Admin1234!")
else:
    print("ℹ️  사용자 데이터가 이미 존재합니다. 건너뜁니다.")

# ── 차량 ──────────────────────────────────────────────
if db.query(models.Vehicle).count() == 0:
    print("초기 차량 데이터를 생성합니다...")
    seed_vehicles = [
        {"vehicle_number": "12가 3456", "vehicle_type": "탱크로리 20톤", "capacity": 20000},
        {"vehicle_number": "34나 7890", "vehicle_type": "탱크로리 15톤", "capacity": 15000},
        {"vehicle_number": "56다 1234", "vehicle_type": "탱크로리 20톤", "capacity": 20000},
        {"vehicle_number": "78라 5678", "vehicle_type": "탱크로리 10톤", "capacity": 10000},
        {"vehicle_number": "90마 9012", "vehicle_type": "탱크로리 15톤", "capacity": 15000},
    ]
    for v in seed_vehicles:
        db.add(models.Vehicle(**v))
    db.commit()
    print(f"✅ 차량 {len(seed_vehicles)}대 생성 완료")
else:
    print("ℹ️  차량 데이터가 이미 존재합니다. 건너뜁니다.")

# ── 품목 ──────────────────────────────────────────────
if db.query(models.Item).count() == 0:
    print("초기 품목 데이터를 생성합니다...")
    seed_items = [
        "황산 (H₂SO₄)",
        "염산 (HCl)",
        "질산 (HNO₃)",
        "수산화나트륨 (NaOH)",
        "암모니아수 (NH₃)",
        "과산화수소 (H₂O₂)",
        "톨루엔",
        "메탄올",
        "에탄올",
    ]
    for name in seed_items:
        db.add(models.Item(name=name))
    db.commit()
    print(f"✅ 품목 {len(seed_items)}개 생성 완료")
else:
    print("ℹ️  품목 데이터가 이미 존재합니다. 건너뜁니다.")

# ── 고객사 ──────────────────────────────────────────────
if db.query(models.Company).count() == 0:
    print("초기 고객사 데이터를 생성합니다...")
    seed_companies = [
        {"name": "한화케미칼", "address": "서울시 중구"},
        {"name": "LG화학", "address": "서울시 영등포구"},
        {"name": "롯데케미칼", "address": "서울시 송파구"},
        {"name": "SK이노베이션", "address": "서울시 종로구"},
        {"name": "금호석유화학", "address": "서울시 강남구"},
    ]
    for c in seed_companies:
        db.add(models.Company(name=c["name"], address=c["address"]))
    db.commit()
    print(f"✅ 고객사 {len(seed_companies)}개 생성 완료")
else:
    print("ℹ️  고객사 데이터가 이미 존재합니다. 건너뜁니다.")

db.close()
print("\n✅ 초기화 완료!")
