import base64
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Union

KST = timezone(timedelta(hours=9))

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import false as sa_false, func, or_
from sqlalchemy.orm import Session, selectinload

import models
import schemas
from database import get_db
from routers.auth import get_current_user


def get_drive_service():
    """Google Drive API 서비스 객체 생성. 환경변수 미비 시 None."""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    refresh_token = os.getenv("GOOGLE_REFRESH_TOKEN")
    if not all([client_id, client_secret, refresh_token]):
        return None
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        client_id=client_id,
        client_secret=client_secret,
        token_uri="https://oauth2.googleapis.com/token",
    )
    return build("drive", "v3", credentials=creds)


# ── 드라이브 파일·폴더 이름 다듬기 ─────────────────────────────
# 윈도우에서 파일 이름에 쓸 수 없는 문자. 내려받은 뒤 열리지 않는 일을 막는다.
_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


def _clean_name_part(s: Optional[str], fallback: str = "미상") -> str:
    s = _BAD_NAME_CHARS.sub("_", (s or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s or fallback


def _item_short_name(item_name: Optional[str]) -> str:
    """품목에서 화학식 괄호를 뺀다: '황산 (H₂SO₄)' → '황산'"""
    base = re.split(r"[(（]", item_name or "", 1)[0]
    return _clean_name_part(base, "품목미상")


def weighing_photo_name(d, uploaded_kst: datetime, batch_no: int, seq: int,
                        original_filename: Optional[str]) -> str:
    """계근표 사진의 드라이브 파일 이름.
    배송번호_기사_고객사_배송날짜_계근표등록시각_품목[_N회차]_순번.확장자"""
    ext = os.path.splitext(original_filename or "")[1].lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,5}", ext or ""):
        ext = ".jpg"
    parts = [
        f"D{d.id:03d}",
        _clean_name_part(d.driver_user.name if d.driver_user else None, "미배정"),
        _clean_name_part(d.company, "고객사미상"),
        (d.scheduled_date or "").replace("-", "") or "날짜미상",
        uploaded_kst.strftime("%H%M"),
        _item_short_name(d.item_name),
    ]
    name = "_".join(parts)
    if batch_no and batch_no > 1:
        name += f"_{batch_no}회차"
    return f"{name}_{seq}{ext}"


def weighing_photo_folders(company: Optional[str]) -> List[str]:
    """계근표 저장 위치: 기본 폴더 / 완료 / 고객사"""
    return ["완료", _clean_name_part(company, "고객사미상")]


def chat_photo_name(d, uploader_name: Optional[str], uploaded_kst: datetime,
                    original_filename: Optional[str]) -> str:
    """대화 사진의 드라이브 파일 이름.
    배송번호_올린사람_고객사_배송날짜_올린시각(초까지)_대화.확장자

    계근표와 달리 한 장씩 따로 올라와 순번을 매길 수 없어, 같은 분에 여러 장을
    보내도 겹치지 않도록 초까지 넣는다. 품목은 현장 사진에 쓸모가 적어 뺀다."""
    ext = os.path.splitext(original_filename or "")[1].lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,5}", ext or ""):
        ext = ".jpg"
    parts = [
        f"D{d.id:03d}",
        _clean_name_part(uploader_name, "미상"),
        _clean_name_part(d.company, "고객사미상"),
        (d.scheduled_date or "").replace("-", "") or "날짜미상",
        uploaded_kst.strftime("%H%M%S"),
        "대화",
    ]
    return "_".join(parts) + ext


def chat_photo_folders(company: Optional[str]) -> List[str]:
    """대화 사진 저장 위치: 기본 폴더 / 대화 / 고객사"""
    return ["대화", _clean_name_part(company, "고객사미상")]


def _ensure_folder(service, parent_id: str, name: str) -> str:
    """parent_id 아래에 name 폴더를 찾고, 없으면 만들어 ID를 돌려준다."""
    safe = name.replace("\\", "\\\\").replace("'", "\\'")
    q = (f"name = '{safe}' and mimeType = 'application/vnd.google-apps.folder' "
         f"and '{parent_id}' in parents and trashed = false")
    found = service.files().list(q=q, fields="files(id)").execute().get("files", [])
    if found:
        return found[0]["id"]
    created = service.files().create(
        body={"name": name, "mimeType": "application/vnd.google-apps.folder",
              "parents": [parent_id]},
        fields="id",
    ).execute()
    return created["id"]


def resolve_drive_folder(service, subfolder: Union[str, List[str], None]) -> Optional[str]:
    """기본 폴더에서 시작해 하위 폴더를 따라 내려가며 ID를 돌려준다 (없으면 생성)."""
    folder_id = os.getenv("GOOGLE_DRIVE_FOLDER_ID")
    if not folder_id:
        return None
    if not subfolder:
        return folder_id
    names = [subfolder] if isinstance(subfolder, str) else list(subfolder)
    for name in names:
        if name:
            folder_id = _ensure_folder(service, folder_id, name)
    return folder_id


def _upload_to_drive(contents: bytes, filename: str, mime_type: str,
                     subfolder: Union[str, List[str], None] = None) -> Optional[str]:
    """Google Drive에 파일 업로드(비공개), 파일 ID 반환. 실패 시 None.
    subfolder는 폴더 이름 하나 또는 여러 단계의 목록. 없으면 만들어 저장한다."""
    try:
        from googleapiclient.http import MediaIoBaseUpload

        service = get_drive_service()
        if not service:
            return None
        folder_id = resolve_drive_folder(service, subfolder)
        if not folder_id:
            return None

        file_metadata = {"name": filename, "parents": [folder_id]}
        media = MediaIoBaseUpload(io.BytesIO(contents), mimetype=mime_type)
        file = service.files().create(body=file_metadata, media_body=media, fields="id").execute()
        # 공개 권한을 걸지 않음 - 열람은 서버 프록시(/api/photos)가 권한 확인 후 제공
        return file.get("id")
    except Exception as e:
        import traceback
        print(f"[Drive 업로드 실패] {e}")
        traceback.print_exc()
        return None

router = APIRouter()

# 통합 흐름 (출하·입하 동일): 대기중→업무시작→상차→하차→계근표등록→완료
# weighed(계근표등록)는 사진 등록 시 거쳐가는 단계로, 등록 즉시 완료로 자동 전환
FLOW = ["wait", "start", "loaded", "unloaded", "weighed", "done"]

ADMIN_ROLES = ("admin", "superadmin")

# 영업 담당자용 열람 전용 역할. 전체 배송건을 보고 대화에는 글을 쓸 수 있지만
# 그 밖의 것은 바꾸지 못한다.
OBSERVER_ROLE = "observer"


def _forbid_observer(current_user: models.User, what: str):
    if current_user.role == OBSERVER_ROLE:
        raise HTTPException(status_code=403, detail=f"열람 전용 계정은 {what}.")

STATUS_LABELS = {
    "wait": "대기중", "start": "업무시작", "loaded": "상차",
    "unloaded": "하차", "weighed": "계근표 등록", "done": "완료", "cancel": "취소",
}

STATUS_TIME_FIELDS = {
    "start": "work_start_time",
    "loaded": "loading_complete_time",
    "unloaded": "unloaded_time",
    "weighed": "weighed_time",
    "done": "complete_time",
}


def _validate_status_transition(d, new_status: str):
    """상태 변경이 흐름의 바로 다음 단계인지 검증."""
    if new_status == "cancel":
        if d.status != "wait":
            raise HTTPException(status_code=400, detail="대기중 상태에서만 취소할 수 있습니다.")
        return
    if new_status in ("weighed", "done"):
        raise HTTPException(status_code=400, detail="완료는 계근표 사진 등록을 통해 처리됩니다.")
    if new_status not in FLOW:
        raise HTTPException(status_code=400, detail="알 수 없는 상태값입니다.")
    if d.status not in FLOW:
        raise HTTPException(status_code=400, detail=f"현재 상태({STATUS_LABELS.get(d.status, d.status)})에서는 변경할 수 없습니다.")
    if FLOW.index(new_status) != FLOW.index(d.status) + 1:
        raise HTTPException(
            status_code=400,
            detail=f"순서에 맞지 않는 상태 변경입니다. (현재: {STATUS_LABELS.get(d.status)}, 요청: {STATUS_LABELS.get(new_status)})",
        )


def get_flow(delivery_type: str):
    return FLOW  # 출하·입하 동일한 통합 흐름


def _apply_visibility_filter(query, db: Session, current_user: models.User):
    """역할별 배송카드 열람 범위 필터.
    superadmin: 전체 / driver: 본인 배차 건 / admin: 본인 생성 + 열람 지정된 건
    소프트 삭제된 카드는 모두 제외"""
    query = query.filter(models.Delivery.is_deleted.is_not(True))
    if current_user.role == "driver":
        return query.filter(models.Delivery.driver_id == current_user.id)
    if current_user.role == "admin":
        visible_ids = db.query(models.DeliveryViewer.delivery_id).filter(
            models.DeliveryViewer.user_id == current_user.id
        )
        return query.filter(or_(
            models.Delivery.created_by == current_user.id,
            models.Delivery.id.in_(visible_ids),
        ))
    if current_user.role in ("superadmin", "observer"):
        return query          # observer(영업)는 전체를 보되 바꾸지는 못한다
    # 알 수 없는 역할은 아무것도 보여주지 않는다.
    # 예전에는 여기가 그냥 'return query' 여서, 역할을 하나 더 만들면
    # 조용히 전체가 보이는 쪽으로 샜다.
    return query.filter(sa_false())


def _can_view_delivery(d: models.Delivery, db: Session, current_user: models.User) -> bool:
    if current_user.role in ("superadmin", "observer"):
        return True
    if current_user.role == "driver":
        return d.driver_id == current_user.id
    if d.created_by == current_user.id:
        return True
    return db.query(models.DeliveryViewer).filter(
        models.DeliveryViewer.delivery_id == d.id,
        models.DeliveryViewer.user_id == current_user.id,
    ).first() is not None


def _require_view(d: models.Delivery, db: Session, current_user: models.User):
    if d.is_deleted:
        raise HTTPException(status_code=404, detail="삭제된 배송카드입니다.")
    if not _can_view_delivery(d, db, current_user):
        raise HTTPException(status_code=403, detail="이 배송카드에 접근할 권한이 없습니다.")


def _notify_targets(d: models.Delivery, exclude_user_id: int):
    """알림 수신자: 카드 생성 관리자 + 배차한 관리자 + 담당 기사 (행위자 제외)"""
    targets = {d.created_by, d.assigned_by, d.driver_id}
    targets.discard(None)
    targets.discard(exclude_user_id)
    return list(targets)


@router.get("/", response_model=List[schemas.DeliveryListResponse])
def get_deliveries(
    status: Optional[str] = None,
    driver_id: Optional[int] = None,
    date: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    delivery_type: Optional[str] = None,
    company: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    query = _apply_visibility_filter(db.query(models.Delivery), db, current_user)

    if current_user.role != "driver" and driver_id:
        query = query.filter(models.Delivery.driver_id == driver_id)

    if company:
        query = query.filter(models.Delivery.company == company)

    if status:
        query = query.filter(models.Delivery.status == status)
    if delivery_type:
        # 과거 데이터는 delivery_type이 비어 있을 수 있고, 그때는 출하로 취급한다
        if delivery_type == "출하":
            query = query.filter(or_(models.Delivery.delivery_type == "출하",
                                     models.Delivery.delivery_type.is_(None),
                                     models.Delivery.delivery_type == ""))
        else:
            query = query.filter(models.Delivery.delivery_type == delivery_type)
    if date:
        query = query.filter(models.Delivery.scheduled_date == date)
    if date_from:
        query = query.filter(models.Delivery.scheduled_date >= date_from)
    if date_to:
        query = query.filter(models.Delivery.scheduled_date <= date_to)

    return (
        # 기사 정보는 한 번에 같이 가져온다 (건마다 따로 물어보지 않도록)
        query.options(selectinload(models.Delivery.driver_user))
        .order_by(
            models.Delivery.driver_id.isnot(None),      # 배차 미등록 카드를 최상단에
            models.Delivery.scheduled_date.desc(),      # 그 다음 최신 날짜순
            models.Delivery.delivery_time,              # 같은 날짜는 이른 시간순
        )
        .all()
    )


@router.post("/", response_model=schemas.DeliveryResponse)
def create_delivery(
    delivery: schemas.DeliveryCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    # 권한 플래그가 켜져 있어도 열람 전용 계정은 만들 수 없다.
    # 플래그만 보면, 영업 계정에 실수로 권한을 켰을 때 그대로 통과한다.
    _forbid_observer(current_user, "배송 카드를 만들 수 없습니다")
    if current_user.role != "superadmin" and not current_user.can_create_delivery:
        raise HTTPException(status_code=403, detail="배송 카드 생성 권한이 없습니다.")

    db_delivery = models.Delivery(**delivery.dict(exclude={"viewer_ids"}), created_by=current_user.id)
    db.add(db_delivery)
    db.flush()
    for uid in set(delivery.viewer_ids or []):
        if uid != current_user.id:
            db.add(models.DeliveryViewer(delivery_id=db_delivery.id, user_id=uid))
    db.commit()
    db.refresh(db_delivery)
    return db_delivery


@router.patch("/{delivery_id}/viewers")
def update_viewers(
    delivery_id: int,
    body: schemas.DeliveryViewersUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """열람 허용 관리자 변경 — 카드 생성자 또는 슈퍼관리자만 가능"""
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    if d.is_deleted:
        raise HTTPException(status_code=404, detail="삭제된 배송카드입니다.")
    if current_user.role != "superadmin" and d.created_by != current_user.id:
        raise HTTPException(status_code=403, detail="카드 생성자 또는 슈퍼관리자만 공개 대상을 변경할 수 있습니다.")
    db.query(models.DeliveryViewer).filter(models.DeliveryViewer.delivery_id == delivery_id).delete()
    for uid in set(body.viewer_ids or []):
        if uid != d.created_by:
            db.add(models.DeliveryViewer(delivery_id=delivery_id, user_id=uid))
    db.commit()
    return {"success": True}


# ── 배송카드 대화 ──────────────────────────────────────
def _get_delivery_for_chat(delivery_id: int, db: Session, current_user: models.User) -> models.Delivery:
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    return d


def _message_response(m: models.DeliveryMessage) -> schemas.MessageResponse:
    return schemas.MessageResponse(
        id=m.id,
        delivery_id=m.delivery_id,
        user_id=m.user_id,
        user_name=m.user.name if m.user else "-",
        user_role=m.user.role if m.user else "",
        content=m.content or "",
        drive_file_id=m.drive_file_id,
        created_at=m.created_at,
    )


def _mark_read(delivery_id: int, db: Session, current_user: models.User):
    read = db.query(models.DeliveryMessageRead).filter(
        models.DeliveryMessageRead.delivery_id == delivery_id,
        models.DeliveryMessageRead.user_id == current_user.id,
    ).first()
    now = datetime.utcnow()
    if read:
        read.last_read_at = now
    else:
        db.add(models.DeliveryMessageRead(
            delivery_id=delivery_id, user_id=current_user.id, last_read_at=now,
        ))


@router.get("/unread-counts")
def get_unread_counts(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """배송카드별 안 읽은 메시지 개수 { delivery_id: count }"""
    q = _apply_visibility_filter(db.query(models.Delivery.id), db, current_user)
    ids = [r[0] for r in q.all()]
    if not ids:
        return {}
    reads = {
        r.delivery_id: r.last_read_at
        for r in db.query(models.DeliveryMessageRead).filter(
            models.DeliveryMessageRead.user_id == current_user.id,
            models.DeliveryMessageRead.delivery_id.in_(ids),
        ).all()
    }
    msgs = db.query(models.DeliveryMessage).filter(
        models.DeliveryMessage.delivery_id.in_(ids),
        models.DeliveryMessage.user_id != current_user.id,
    ).all()
    counts = {}
    for m in msgs:
        last_read = reads.get(m.delivery_id)
        if last_read is None or m.created_at > last_read:
            counts[m.delivery_id] = counts.get(m.delivery_id, 0) + 1
    return counts


@router.get("/{delivery_id}/messages", response_model=List[schemas.MessageResponse])
def get_messages(
    delivery_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _get_delivery_for_chat(delivery_id, db, current_user)
    msgs = (
        db.query(models.DeliveryMessage)
        .filter(models.DeliveryMessage.delivery_id == delivery_id)
        .order_by(models.DeliveryMessage.created_at)
        .all()
    )
    _mark_read(delivery_id, db, current_user)
    db.commit()
    return [_message_response(m) for m in msgs]


@router.post("/{delivery_id}/messages", response_model=schemas.MessageResponse)
def send_message(
    delivery_id: int,
    body: schemas.MessageCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    d = _get_delivery_for_chat(delivery_id, db, current_user)
    content = (body.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="메시지 내용을 입력해주세요.")
    m = models.DeliveryMessage(delivery_id=delivery_id, user_id=current_user.id, content=content)
    db.add(m)
    _mark_read(delivery_id, db, current_user)
    db.commit()
    db.refresh(m)
    from routers.push import send_push_to_users
    preview = content if len(content) <= 40 else content[:40] + "…"
    background_tasks.add_task(
        send_push_to_users, _notify_targets(d, current_user.id),
        f"💬 {current_user.name}: 새 메시지",
        f"D{d.id:03d} — {preview}",
        f"/?open={d.id}",
    )
    return _message_response(m)


@router.post("/{delivery_id}/messages/photo", response_model=schemas.MessageResponse)
async def send_photo_message(
    delivery_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    content: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    d = _get_delivery_for_chat(delivery_id, db, current_user)
    contents = await file.read()
    mime = file.content_type or "image/jpeg"
    # 올린 사람 이름을 쓴다 (기사든 관리자든)
    drive_name = chat_photo_name(d, current_user.name, datetime.now(KST), file.filename)
    drive_id = _upload_to_drive(contents, drive_name, mime,
                                subfolder=chat_photo_folders(d.company))
    if not drive_id:
        raise HTTPException(status_code=500, detail="사진 업로드에 실패했습니다.")
    m = models.DeliveryMessage(
        delivery_id=delivery_id, user_id=current_user.id,
        content=(content or "").strip(), drive_file_id=drive_id,
        drive_renamed=True,
    )
    db.add(m)
    _mark_read(delivery_id, db, current_user)
    db.commit()
    db.refresh(m)
    from routers.push import send_push_to_users
    background_tasks.add_task(
        send_push_to_users, _notify_targets(d, current_user.id),
        f"💬 {current_user.name}: 사진을 보냈습니다",
        f"D{d.id:03d} 배송카드 대화",
        f"/?open={d.id}",
    )
    return _message_response(m)


# ── 유의사항 확인(동의) 기록 ──────────────────────────
@router.get("/my-notice-acks")
def my_notice_acks(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """내가 유의사항에 동의한 배송카드 ID 목록 (기사 목록 화면의 정보 가림 판정용)"""
    rows = db.query(models.DeliveryNoticeAck.delivery_id).filter(
        models.DeliveryNoticeAck.user_id == current_user.id).all()
    return [r[0] for r in rows]



@router.get("/{delivery_id}/notice-ack")
def get_notice_acks(
    delivery_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """이 배송카드의 유의사항 확인 기록 목록"""
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    acks = db.query(models.DeliveryNoticeAck).filter(
        models.DeliveryNoticeAck.delivery_id == delivery_id).all()
    return [
        {"user_id": a.user_id, "user_name": a.user.name if a.user else "-",
         "stage": a.stage, "agreed_at": a.agreed_at.isoformat()}
        for a in acks
    ]


@router.post("/{delivery_id}/notice-ack")
def create_notice_ack(
    delivery_id: int,
    stage: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """유의사항 확인(동의) 기록 - 동의 시점의 유의사항 전문을 함께 저장.
    stage 없음: 배송지(고객사) 주의사항 / stage=loaded·unloaded: 단계별 안전 유의사항"""
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)

    existing = db.query(models.DeliveryNoticeAck).filter(
        models.DeliveryNoticeAck.delivery_id == delivery_id,
        models.DeliveryNoticeAck.user_id == current_user.id,
        models.DeliveryNoticeAck.stage.is_(None) if stage is None
        else models.DeliveryNoticeAck.stage == stage,
    ).first()
    if existing:
        return {"success": True, "already": True}

    # 동의 시점의 유의사항 내용을 증빙으로 저장
    if stage:
        # 유의사항은 출하·입하마다 다르므로 이 배송건의 유형 것만 담는다.
        # 옛 배송건은 유형이 비어 있을 수 있고, 그때는 목록 필터와 같이 출하로 본다.
        dtype = "입하" if d.delivery_type == "입하" else "출하"
        snapshot = [
            {"content": n.content, "drive_file_id": n.drive_file_id}
            for n in db.query(models.StageNotice).filter(
                models.StageNotice.stage == stage,
                models.StageNotice.delivery_type == dtype,
            ).order_by(models.StageNotice.order_num).all()
        ]
    else:
        company = db.query(models.Company).filter(models.Company.name == d.company).first()
        snapshot = [
            {"content": n.content, "drive_file_id": n.drive_file_id}
            for n in company.notices
        ] if company else []
    db.add(models.DeliveryNoticeAck(
        delivery_id=delivery_id, user_id=current_user.id, stage=stage,
        notices_snapshot=json.dumps(snapshot, ensure_ascii=False),
    ))
    db.commit()
    return {"success": True}


@router.get("/{delivery_id}", response_model=schemas.DeliveryResponse)
def get_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    return d


@router.patch("/{delivery_id}/status")
def update_status(
    delivery_id: int,
    update: schemas.DeliveryUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    _forbid_observer(current_user, "배송 상태를 바꿀 수 없습니다")

    # 기사는 7일 이내 배송만 수정 가능
    if current_user.role == "driver":
        from datetime import timedelta
        cutoff = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")
        if d.scheduled_date < cutoff:
            raise HTTPException(status_code=403, detail="7일이 지난 배송은 수정할 수 없습니다.")

    if update.status:
        _validate_status_transition(d, update.status)
        d.status = update.status
    if update.work_start_time:
        d.work_start_time = update.work_start_time
    if update.loading_complete_time:
        d.loading_complete_time = update.loading_complete_time
    if update.unloaded_time:
        d.unloaded_time = update.unloaded_time
    if update.complete_memo is not None:
        d.complete_memo = update.complete_memo

    d.updated_at = datetime.utcnow()
    db.commit()
    return {"success": True}


@router.patch("/{delivery_id}/assign")
def assign_vehicle(
    delivery_id: int,
    assign: schemas.DeliveryAssign,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """배차 권한자: 기사/차량 배정"""
    _forbid_observer(current_user, "배차할 수 없습니다")
    if current_user.role != "superadmin" and not current_user.can_assign_vehicle:
        raise HTTPException(status_code=403, detail="배차 권한이 없습니다.")
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    prev_driver_id = d.driver_id          # 알림 문구를 신규/변경으로 나누기 위해 미리 둔다
    d.driver_id = assign.driver_id
    d.assigned_by = current_user.id
    if assign.vehicle_number:
        d.vehicle_number = assign.vehicle_number
    else:
        # 기사를 바꾸면 차량번호도 새 기사 것으로 맞춘다.
        # 새 기사에게 차량번호가 없으면 비운다 — 예전에는 그대로 두어서
        # 이전 기사의 차량번호가 남아 있었다.
        driver = db.query(models.User).filter(models.User.id == assign.driver_id).first()
        d.vehicle_number = driver.vehicle_number if driver else None
    d.updated_at = datetime.utcnow()
    db.commit()
    # 배차 알림
    from routers.push import send_push_to_users
    is_change = prev_driver_id is not None and prev_driver_id != d.driver_id
    when = f"D{d.id:03d} · {d.scheduled_date} {d.delivery_time or ''}".rstrip()

    # 새로 맡게 된 기사
    background_tasks.add_task(
        send_push_to_users, [d.driver_id],
        "🚛 배차가 등록되었습니다" if is_change else "🚛 새 배차가 등록되었습니다",
        f"{when} — 카드를 열어 확인해주세요.",
        f"/?open={d.id}",
    )
    # 배차가 넘어간 기존 기사 — 알리지 않으면 카드가 말없이 사라진다.
    # 더는 볼 수 없는 카드라 여는 주소 대신 목록으로 보낸다.
    if is_change:
        background_tasks.add_task(
            send_push_to_users, [prev_driver_id],
            "🔄 배차가 다른 기사로 변경되었습니다",
            f"{when} — 더 이상 담당하지 않습니다.",
            "/",
        )
    return {"success": True}


@router.patch("/{delivery_id}/revert")
def revert_status(
    delivery_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """상태를 이전 단계로 되돌리기.

    관리자는 기간 제한 없이, 기사는 본인 배송을 7일 이내까지 되돌릴 수 있다.
    (기사의 7일 제한은 상태 변경과 같은 규칙이다)
    계근표를 잘못 올렸을 때 완료를 취소하고 다시 올리는 데 쓴다.
    """
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    _forbid_observer(current_user, "되돌릴 수 없습니다")

    if current_user.role == "driver":
        if d.driver_id != current_user.id:
            raise HTTPException(status_code=403, detail="본인 배송만 되돌릴 수 있습니다.")
        from datetime import timedelta
        cutoff = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")
        if (d.scheduled_date or "") < cutoff:
            raise HTTPException(
                status_code=403,
                detail="7일이 지난 배송은 기사가 되돌릴 수 없습니다. 관리자에게 요청해주세요.")
    elif current_user.role != "superadmin" and not (current_user.can_create_delivery or current_user.can_assign_vehicle):
        raise HTTPException(status_code=403, detail="권한이 없습니다.")

    # 취소 철회: 대기중으로 복구하되 배차는 비운다.
    # 취소된 뒤 그 기사가 다른 일을 맡았을 수 있어, 옛 배차를 그대로 되살리면
    # 엉뚱한 기사에게 배송이 붙는다. 되살린 뒤 다시 배차하는 것이 맞다.
    if d.status == "cancel":
        d.status = "wait"
        d.driver_id = None
        d.vehicle_number = None
        d.assigned_by = None
        d.updated_at = datetime.utcnow()
        db.commit()
        return {"success": True, "new_status": "wait", "driver_cleared": True}

    if d.status not in FLOW:
        raise HTTPException(status_code=400, detail="되돌릴 수 없는 상태입니다.")

    idx = FLOW.index(d.status)
    if idx == 0:
        raise HTTPException(status_code=400, detail="이미 첫 번째 단계(대기중)입니다.")

    prev_status = FLOW[idx - 1]
    if prev_status == "weighed":
        # 계근표 등록은 거쳐가는 단계이므로 완료에서 되돌리면 하차로
        prev_status = "unloaded"
    d.status = prev_status

    # 되돌린 지점보다 뒤 단계의 시간 기록만 초기화
    new_idx = FLOW.index(prev_status)
    later_stages = FLOW[new_idx + 1:]
    for later_status in later_stages:
        field = STATUS_TIME_FIELDS.get(later_status)
        if field:
            setattr(d, field, None)
        if later_status == "done":
            d.complete_memo = None

    # 되돌린 단계의 안전 유의사항 확인 기록 삭제 → 재진행 시 다시 확인
    db.query(models.DeliveryNoticeAck).filter(
        models.DeliveryNoticeAck.delivery_id == delivery_id,
        models.DeliveryNoticeAck.stage.in_(later_stages),
    ).delete(synchronize_session=False)

    d.updated_at = datetime.utcnow()
    db.commit()
    return {"success": True, "new_status": prev_status}


@router.post("/{delivery_id}/photos")
async def upload_photos(
    delivery_id: int,
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(...),
    complete_memo: str = Form(""),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    _forbid_observer(current_user, "계근표를 등록할 수 없습니다")

    # 하차 상태에서만 계근표 등록 가능 (등록 시 계근표등록→완료로 자동 전환)
    if d.status != "unloaded":
        raise HTTPException(
            status_code=400,
            detail=f"하차 상태에서만 계근표를 등록할 수 있습니다. (현재: {STATUS_LABELS.get(d.status, d.status)})",
        )

    # 이번 등록의 회차 번호. 되돌린 뒤 다시 올리면 이전 사진은 그대로 두고 회차만 올린다.
    last_batch = db.query(func.max(models.DeliveryPhoto.batch_no)).filter(
        models.DeliveryPhoto.delivery_id == delivery_id).scalar()
    batch_no = (last_batch or 0) + 1

    uploaded_kst = datetime.now(KST)
    folders = weighing_photo_folders(d.company)

    for seq, file in enumerate(files, start=1):
        contents = await file.read()
        mime = file.content_type or "image/jpeg"
        fname = file.filename or "photo.jpg"
        # 드라이브에는 알아볼 수 있는 이름으로 저장한다 (원본 이름은 DB에 남긴다)
        drive_name = weighing_photo_name(d, uploaded_kst, batch_no, seq, fname)

        drive_id = _upload_to_drive(contents, drive_name, mime, subfolder=folders)
        if drive_id:
            db.add(models.DeliveryPhoto(
                delivery_id=delivery_id,
                photo_data="",
                drive_file_id=drive_id,
                filename=fname,
                batch_no=batch_no,
                drive_renamed=True,
            ))
        else:
            photo_data = f"data:{mime};base64," + base64.b64encode(contents).decode()
            db.add(models.DeliveryPhoto(
                delivery_id=delivery_id,
                photo_data=photo_data,
                filename=fname,
                batch_no=batch_no,
                drive_renamed=True,   # 드라이브에 없는 사진은 정리 대상이 아님
            ))

    # 계근표 등록 시각 기록 후 완료로 자동 전환
    now_hm = datetime.now(KST).strftime("%H:%M")
    d.status = "done"
    d.weighed_time = now_hm
    d.complete_time = now_hm
    d.complete_memo = complete_memo
    d.updated_at = datetime.utcnow()
    db.commit()
    # 관리자(생성자·배차자)에게 계근표 등록 알림
    from routers.push import send_push_to_users
    background_tasks.add_task(
        send_push_to_users, _notify_targets(d, current_user.id),
        "📄 계근표 등록 완료",
        f"D{d.id:03d} {d.company} — {current_user.name}님이 계근표를 등록했습니다.",
        f"/?open={d.id}",
    )
    return {"success": True, "photos_uploaded": len(files)}


@router.patch("/{delivery_id}/edit")
def edit_delivery(
    delivery_id: int,
    body: schemas.DeliveryEdit,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """배송정보 권한자: 배송 카드 내용 수정"""
    _forbid_observer(current_user, "배송 정보를 고칠 수 없습니다")
    if current_user.role != "superadmin" and not current_user.can_create_delivery:
        raise HTTPException(status_code=403, detail="배송 정보 수정 권한이 없습니다.")
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    if body.company is not None:
        d.company = body.company
    if body.destination is not None:
        d.destination = body.destination
    if body.item_name is not None:
        d.item_name = body.item_name
    if body.quantity is not None:
        d.quantity = body.quantity
    if body.scheduled_date is not None:
        d.scheduled_date = body.scheduled_date
    if body.delivery_time is not None:
        d.delivery_time = body.delivery_time
    if body.delivery_type is not None:
        d.delivery_type = body.delivery_type
    if body.notes is not None:
        d.notes = body.notes
    if body.kakao_room is not None:
        d.kakao_room = body.kakao_room or None
    d.updated_at = datetime.utcnow()
    db.commit()
    return {"success": True}


@router.delete("/{delivery_id}")
def delete_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    if current_user.role not in ADMIN_ROLES:
        raise HTTPException(status_code=403, detail="관리자만 삭제할 수 있습니다.")
    d = db.query(models.Delivery).filter(models.Delivery.id == delivery_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="배송을 찾을 수 없습니다.")
    _require_view(d, db, current_user)
    # 소프트 삭제: 데이터(대화·사진·유의사항 동의 기록)는 보존하고 화면에서만 숨김
    d.is_deleted = True
    d.updated_at = datetime.utcnow()
    db.commit()
    return {"success": True}
