from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime


# ── Company (고객사) ──────────────────────────────────────
class CompanyNoticeCreate(BaseModel):
    content: str


class CompanyNoticeUpdate(BaseModel):
    content: str


class CompanyNoticeResponse(BaseModel):
    id: int
    content: str
    drive_file_id: Optional[str] = None
    order_num: int

    class Config:
        from_attributes = True


# ── 단계별 안전 유의사항 (상차/하차) ──────────────────────
class StageNoticeCreate(BaseModel):
    stage: str
    delivery_type: str = "출하"
    content: str


class StageNoticeUpdate(BaseModel):
    content: str


class StageNoticeResponse(BaseModel):
    id: int
    stage: str
    delivery_type: str = "출하"
    content: str
    drive_file_id: Optional[str] = None
    order_num: int

    class Config:
        from_attributes = True


class CompanyCreate(BaseModel):
    name: str
    address: Optional[str] = None
    contact_name: Optional[str] = None
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    notes: Optional[str] = None


class CompanyUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    contact_name: Optional[str] = None
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    notes: Optional[str] = None


class CompanyResponse(BaseModel):
    id: int
    name: str
    address: Optional[str]
    contact_name: Optional[str]
    contact_email: Optional[str]
    contact_phone: Optional[str]
    notes: Optional[str]
    is_active: bool
    notices: List[CompanyNoticeResponse] = []

    class Config:
        from_attributes = True


# ── Item (품목) ──────────────────────────────────────
class ItemCreate(BaseModel):
    name: str


class ItemResponse(BaseModel):
    id: int
    name: str
    is_active: bool

    class Config:
        from_attributes = True


# ── User ──────────────────────────────────────────
class UserBase(BaseModel):
    name: str
    username: str
    role: str
    department: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    can_create_delivery: bool = False
    can_assign_vehicle: bool = False
    push_enabled: bool = True
    vehicle_id: Optional[int] = None
    vehicle_number: Optional[str] = None
    vehicle_type: Optional[str] = None


class UserCreate(UserBase):
    password: str


class UserUpdate(BaseModel):
    name: Optional[str] = None
    department: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    vehicle_id: Optional[int] = None
    vehicle_number: Optional[str] = None
    vehicle_type: Optional[str] = None


class UserResponse(UserBase):
    id: int
    is_active: bool

    class Config:
        from_attributes = True


class UserPermissionUpdate(BaseModel):
    can_create_delivery: Optional[bool] = None
    can_assign_vehicle: Optional[bool] = None


class PasswordChange(BaseModel):
    password: str
    current_password: Optional[str] = None  # 본인 변경 시 필수


# ── Auth ──────────────────────────────────────────
class Token(BaseModel):
    access_token: str
    token_type: str
    user: UserResponse


# ── Delivery ──────────────────────────────────────
class DeliveryCreate(BaseModel):
    company: str
    destination: str
    item_name: str                          # 품목
    quantity: int                           # 수량 (Kg)
    scheduled_date: str
    delivery_time: str = ""                 # 배송시간 (선택)
    delivery_type: str = "출하"             # 출하 / 입하
    notes: Optional[str] = None
    kakao_room: Optional[str] = None   # 계근표 제출 카톡방 (선택)
    # 배차 정보 (배차 권한자가 별도 설정, 생성 시 없어도 됨)
    driver_id: Optional[int] = None
    vehicle_number: Optional[str] = None
    # 열람 허용 관리자 ID 목록 (생성자와 슈퍼관리자는 항상 열람 가능)
    viewer_ids: List[int] = []


class DeliveryViewersUpdate(BaseModel):
    viewer_ids: List[int]


class DeliveryEdit(BaseModel):
    company: Optional[str] = None
    destination: Optional[str] = None
    item_name: Optional[str] = None
    quantity: Optional[int] = None
    scheduled_date: Optional[str] = None
    delivery_time: Optional[str] = None
    delivery_type: Optional[str] = None
    notes: Optional[str] = None
    kakao_room: Optional[str] = None


class DeliveryAssign(BaseModel):
    driver_id: int
    vehicle_number: Optional[str] = None


class DeliveryUpdate(BaseModel):
    status: Optional[str] = None
    work_start_time: Optional[str] = None
    loading_complete_time: Optional[str] = None
    unloaded_time: Optional[str] = None
    complete_memo: Optional[str] = None


class PhotoResponse(BaseModel):
    id: int
    photo_data: str
    drive_file_id: Optional[str] = None
    filename: Optional[str]
    uploaded_at: datetime
    batch_no: Optional[int] = 1  # 계근표 등록 회차 (기존 사진은 1)

    class Config:
        from_attributes = True


class MessageCreate(BaseModel):
    content: str = ""


class MessageResponse(BaseModel):
    id: int
    delivery_id: int
    user_id: int
    user_name: str
    user_role: str
    content: str
    drive_file_id: Optional[str] = None
    created_at: datetime


class DeliveryResponse(BaseModel):
    id: int
    company: str
    destination: str
    item_name: str
    quantity: int
    driver_id: Optional[int]
    vehicle_number: Optional[str]
    scheduled_date: str
    delivery_time: Optional[str] = None
    delivery_type: str = "출하"
    notes: Optional[str]
    kakao_room: Optional[str] = None
    status: str
    work_start_time: Optional[str] = None
    loading_complete_time: Optional[str]
    unloaded_time: Optional[str]
    weighed_time: Optional[str] = None
    complete_time: Optional[str]
    complete_memo: Optional[str]
    created_at: datetime
    created_by: Optional[int] = None
    viewer_ids: List[int] = []
    driver_user: Optional[UserResponse] = None
    photos: List[PhotoResponse] = []

    class Config:
        from_attributes = True


class DeliveryListResponse(BaseModel):
    """배송 목록용. 사진과 열람지정은 목록 화면이 쓰지 않으므로 빼서 보낸다.

    이 둘은 배송건마다 따로 찾아와야 해서, 1400건이면 헛되이 2800번을 더
    조회했다. 상세 화면은 그 배송건을 따로 불러오므로 종전대로 다 나온다.
    """
    id: int
    company: str
    destination: str
    item_name: str
    quantity: int
    driver_id: Optional[int]
    vehicle_number: Optional[str]
    scheduled_date: str
    delivery_time: Optional[str] = None
    delivery_type: str = "출하"
    notes: Optional[str]
    kakao_room: Optional[str] = None
    status: str
    work_start_time: Optional[str] = None
    loading_complete_time: Optional[str]
    unloaded_time: Optional[str]
    weighed_time: Optional[str] = None
    complete_time: Optional[str]
    complete_memo: Optional[str]
    created_at: datetime
    created_by: Optional[int] = None
    driver_user: Optional[UserResponse] = None

    class Config:
        from_attributes = True
