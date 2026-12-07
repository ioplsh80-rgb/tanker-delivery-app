from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, Boolean
from sqlalchemy.orm import relationship
from datetime import datetime
from database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), nullable=False)
    username = Column(String(50), unique=True, nullable=False, index=True)
    password_hash = Column(String(200), nullable=False)
    role = Column(String(10), nullable=False)          # superadmin / admin / driver
    department = Column(String(100))                   # 소속
    email = Column(String(200))                        # 메일주소
    phone = Column(String(50))                         # 연락처
    can_create_delivery = Column(Boolean, default=False)  # 배송정보 입력 권한
    can_assign_vehicle = Column(Boolean, default=False)   # 배차 권한
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=True)  # 담당 차량 (레거시)
    vehicle_number = Column(String(20))                   # 담당 차량번호
    vehicle_type = Column(String(50))                     # 차량 종류
    is_active = Column(Boolean, default=True)
    # 본인이 알림을 꺼둔 상태. 기기별이 아니라 계정 단위라 휴대폰을 바꿔도 유지된다.
    push_enabled = Column(Boolean, default=True)
    token_valid_from = Column(DateTime, nullable=True)  # 이 시각 이전 발급 토큰은 무효 (비밀번호 변경 시 갱신)
    created_at = Column(DateTime, default=datetime.utcnow)

    deliveries = relationship("Delivery", back_populates="driver_user", foreign_keys="[Delivery.driver_id]")


class Company(Base):
    """고객사 관리"""
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    address = Column(String(200))
    contact_name = Column(String(100))                 # 담당자 성명
    contact_email = Column(String(200))                # 담당자 메일
    contact_phone = Column(String(50))                 # 담당자 연락처
    notes = Column(Text)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    notices = relationship("CompanyNotice", back_populates="company",
                           order_by="CompanyNotice.order_num", cascade="all, delete-orphan")


class CompanyNotice(Base):
    """고객사 주의사항"""
    __tablename__ = "company_notices"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    content = Column(Text, nullable=False)
    drive_file_id = Column(String(200))
    order_num = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)

    company = relationship("Company", back_populates="notices")


class StageNotice(Base):
    """단계별 안전 유의사항 - 전 고객사 공통, 단계 확장 가능.
    출하·입하마다 상차/하차 유의사항을 따로 둔다 (2026-08-24)."""
    __tablename__ = "stage_notices"

    id = Column(Integer, primary_key=True, index=True)
    stage = Column(String(10), nullable=False, index=True)   # loaded(상차) / unloaded(하차)
    delivery_type = Column(String(10), nullable=False, default="출하", index=True)  # 출하 / 입하
    content = Column(Text, nullable=False)
    drive_file_id = Column(String(200))
    order_num = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class Item(Base):
    """품목 관리"""
    __tablename__ = "items"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Delivery(Base):
    __tablename__ = "deliveries"

    id = Column(Integer, primary_key=True, index=True)
    company = Column(String(100), nullable=False)           # 업체명
    destination = Column(String(200), nullable=False)       # 목적지
    item_name = Column(String(100), nullable=False)         # 품목
    quantity = Column(Integer, nullable=False)              # 수량 (Kg)
    driver_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    vehicle_number = Column(String(20))                     # 차량번호 (배송마다 별도 지정)
    scheduled_date = Column(String(10), nullable=False)     # 배송 날짜
    delivery_time = Column(String(5), nullable=True, default="")  # 배송 시간 (선택)

    delivery_type = Column(String(10), default="출하")       # 출하 / 입하
    notes = Column(Text)                                    # 특이사항
    # 계근표를 제출할 카톡방 (선택). 기사가 어느 방에 올릴지 미리 정해둔다.
    kakao_room = Column(String(20), nullable=True)

    # 상태: wait / start / loaded / unloaded / weighed / done / cancel
    # 통합 흐름(출하·입하 동일): 대기중→업무시작→상차→하차→계근표등록→완료
    # (weighed는 계근표 등록 시 거쳐가는 단계로, 등록 즉시 완료로 자동 전환)
    status = Column(String(10), default="wait")

    # 소프트 삭제: 삭제 시 데이터는 보존하고 화면에서만 숨김
    is_deleted = Column(Boolean, default=False)

    # 단계별 시간 기록
    work_start_time = Column(String(5))        # 업무시작
    loading_complete_time = Column(String(5))  # 상차
    unloaded_time = Column(String(5))          # 하차
    weighed_time = Column(String(5))           # 계근표 등록
    complete_time = Column(String(5))          # 완료
    complete_memo = Column(Text)
    driving_time = Column(String(5))           # (구버전) 운행 시작 - 과거 데이터 보존용

    created_by = Column(Integer, ForeignKey("users.id"))
    assigned_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # 배차한 관리자
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    driver_user = relationship("User", foreign_keys=[driver_id], back_populates="deliveries")
    creator = relationship("User", foreign_keys=[created_by])
    photos = relationship("DeliveryPhoto", back_populates="delivery", cascade="all, delete-orphan")
    viewers = relationship("DeliveryViewer", cascade="all, delete-orphan")

    @property
    def viewer_ids(self):
        return [v.user_id for v in self.viewers]


class DeliveryViewer(Base):
    """배송카드 열람 허용 관리자 (지정된 관리자만 카드 열람 가능)"""
    __tablename__ = "delivery_viewers"

    id = Column(Integer, primary_key=True, index=True)
    delivery_id = Column(Integer, ForeignKey("deliveries.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)


class Vehicle(Base):
    __tablename__ = "vehicles"

    id = Column(Integer, primary_key=True, index=True)
    vehicle_number = Column(String(20), unique=True, nullable=False)
    vehicle_type = Column(String(50))
    capacity = Column(Integer)                             # 최대 적재량 (Kg)
    notes = Column(Text)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class DeliveryMessage(Base):
    """배송카드 대화 메시지"""
    __tablename__ = "delivery_messages"

    id = Column(Integer, primary_key=True, index=True)
    delivery_id = Column(Integer, ForeignKey("deliveries.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    content = Column(Text, default="")                    # 텍스트 (사진만 보낼 경우 빈 문자열)
    drive_file_id = Column(String(200))                   # 첨부 사진 Google Drive 파일 ID
    created_at = Column(DateTime, default=datetime.utcnow)
    # 드라이브 파일 이름·폴더를 새 규칙으로 정리했는지 (기존 사진 일괄 정리의 진행 표시)
    drive_renamed = Column(Boolean, default=False)

    user = relationship("User")


class DeliveryMessageRead(Base):
    """배송카드 대화 읽음 기록 (사용자별 마지막 읽은 시각)"""
    __tablename__ = "delivery_message_reads"

    id = Column(Integer, primary_key=True, index=True)
    delivery_id = Column(Integer, ForeignKey("deliveries.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    last_read_at = Column(DateTime, default=datetime.utcnow)


class PushLog(Base):
    """알림 발송 기록.

    예전에는 발송이 실패해도 아무 데도 남지 않아, 기사가 '알림이 안 온다'고 해도
    서버가 보냈는지조차 알 수 없었다. 기기 한 대에 한 줄씩 남긴다.
    등록된 기기가 아예 없는 경우도 남긴다 — 그게 가장 흔한 원인이라서.
    """
    __tablename__ = "push_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    title = Column(String(200))
    body = Column(Text)
    endpoint = Column(Text)              # 어느 기기로 보냈는지 (없으면 기기 미등록)
    ok = Column(Boolean, default=False, index=True)
    detail = Column(String(300))         # 실패 사유 또는 '성공'
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    user = relationship("User")


class DeliveryNoticeAck(Base):
    """유의사항 확인(동의) 기록.
    stage=NULL: 배송지(고객사) 주의사항 / stage='loaded','unloaded': 단계별 안전 유의사항"""
    __tablename__ = "delivery_notice_acks"

    id = Column(Integer, primary_key=True, index=True)
    delivery_id = Column(Integer, ForeignKey("deliveries.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    stage = Column(String(10), nullable=True, index=True)
    agreed_at = Column(DateTime, default=datetime.utcnow)
    notices_snapshot = Column(Text)   # 동의 시점의 유의사항 전문 (JSON) - 증빙용

    user = relationship("User")


class PushSubscription(Base):
    """푸시 알림 수신 기기 등록 (사용자당 여러 기기 가능)"""
    __tablename__ = "push_subscriptions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    endpoint = Column(Text, nullable=False)          # 브라우저 푸시 서비스 주소 (기기 식별)
    subscription_json = Column(Text, nullable=False) # 구독 정보 전체 (JSON)
    created_at = Column(DateTime, default=datetime.utcnow)


class DeliveryPhoto(Base):
    __tablename__ = "delivery_photos"

    id = Column(Integer, primary_key=True, index=True)
    delivery_id = Column(Integer, ForeignKey("deliveries.id"), nullable=False)
    photo_data = Column(Text, nullable=False, default="")  # base64 인코딩 (레거시)
    drive_file_id = Column(String(200))                    # Google Drive 파일 ID
    filename = Column(String(200))
    uploaded_at = Column(DateTime, default=datetime.utcnow)
    # 계근표 등록 회차. 되돌린 뒤 다시 올리면 2, 3...으로 올라간다.
    # 화면에는 최신 회차만 펼쳐 보이고 이전 회차는 접어둔다 (증빙이라 지우지 않음).
    batch_no = Column(Integer, nullable=False, default=1)
    # 드라이브 파일 이름·폴더를 새 규칙으로 정리했는지. 기존 사진 일괄 정리의 진행 표시.
    drive_renamed = Column(Boolean, default=False)

    delivery = relationship("Delivery", back_populates="photos")
