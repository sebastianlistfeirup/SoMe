import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.adapters.youtube import YouTubeAdapter
from app.config import get_settings
from app.db.models import AuditEvent, AuthSession, AuthUser, Cost, Job, MetricSnapshot, Publication, Review, Script, Setting, Topic, VideoVersion
from app.db.session import get_db, init_database
from app.pipeline.approvals import ApprovalError, approve, approve_additional_destinations, approve_destinations, feed_variant, paused, set_pause, transition
from app.pipeline.dispatch import enqueue_publication_jobs, normalize_publish_at
from app.pipeline.release_slots import danish_when, kind_of, next_slot, upcoming
from app.pipeline.jobs import enqueue
from app.pipeline.platforms import FacebookPublisher, InstagramPublisher, TikTokPublisher, YouTubePublisher, manual_export
from app.pipeline.tiktok_auth import open_id as tiktok_open_id
from app.pipeline.tiktok_post import BRANDED_CONSENT, BRANDED_CONTENT_URL, MUSIC_CONSENT, MUSIC_USAGE_URL
from app.pipeline.tiktok_post import creator_mismatches as tiktok_creator_mismatches
from app.pipeline.tiktok_post import creator_view as tiktok_creator_view
from app.pipeline.tiktok_post import from_form as tiktok_from_form
from app.pipeline.variants import AI_LABEL_API, AI_LABEL_DEFAULTS, all_variants
from app.pipeline.audience import sources_comment
from app.pipeline.quality import CATEGORY_LABELS, REJECTION_CATEGORIES, normalize_categories, requires_new_production
from app.pipeline.posts import format_duration, platform_label, post_view, preferred_platform, status_label
from app.pipeline.signed_media import SignedMediaError, create_link, resolve_link

from contextlib import asynccontextmanager

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_database()
    yield


app = FastAPI(title=settings.app_name, docs_url=None, redoc_url=None, lifespan=lifespan)
root = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=root / "static"), name="static")
templates = Jinja2Templates(directory=root / "templates")
templates.env.filters["status_label"] = status_label
templates.env.filters["platform_label"] = platform_label
templates.env.filters["duration"] = format_duration
login_attempts: dict[str, list[float]] = {}
hasher = PasswordHasher()


def current_session(request: Request, db: Session) -> AuthSession | None:
    session_id = request.cookies.get("some_session")
    if not session_id:
        return None
    session = db.get(AuthSession, session_id)
    if not session:
        return None
    expires = session.expires_at.replace(tzinfo=timezone.utc) if session.expires_at.tzinfo is None else session.expires_at
    if expires <= datetime.now(timezone.utc):
        db.delete(session)
        db.commit()
        return None
    return session


def require_user(request: Request, db: Session = Depends(get_db)) -> tuple[AuthUser, AuthSession]:
    session = current_session(request, db)
    if not session:
        raise HTTPException(status_code=401, headers={"X-Login-Required": "true"})
    if session.mfa_pending:
        raise HTTPException(status_code=401, headers={"X-MFA-Required": "true"})
    user = db.get(AuthUser, session.user_id)
    if not user:
        raise HTTPException(status_code=401)
    return user, session


def safe_next(value: str | None) -> str:
    """Only same-site relative paths; never an open redirect."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value or value.startswith("/login"):
        return "/review"
    return value[:500]


def _set_session_cookie(response, session_id: str, minutes: int) -> None:
    # Lax (not Strict) so a link from a notification opens the page while logged in;
    # every state-changing form still requires the per-session CSRF token.
    response.set_cookie("some_session", session_id, httponly=True, secure=settings.secure_cookies, samesite="lax", max_age=minutes * 60, path="/")


def csrf_check(request: Request, csrf_token: str = Form(...), db: Session = Depends(get_db)) -> tuple[AuthUser, AuthSession]:
    user, session = require_user(request, db)
    if not secrets.compare_digest(csrf_token, session.csrf_token):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    return user, session


def render(request: Request, template: str, db: Session, auth: tuple[AuthUser, AuthSession], **context) -> HTMLResponse:
    user, session = auth
    awaiting_count = db.query(VideoVersion).filter(VideoVersion.status == "AWAITING_OWNER").count()
    return templates.TemplateResponse(request, template, {"request": request, "user": user, "csrf_token": session.csrf_token, "paused": paused(db), "app_name": settings.app_name, "awaiting_count": awaiting_count, **context})


@app.exception_handler(401)
async def login_redirect(request: Request, exc: HTTPException):
    if request.url.path.startswith("/healthz"):
        return HTMLResponse("Unauthorized", status_code=401)
    target = quote(safe_next(request.url.path + (f"?{request.url.query}" if request.url.query else "")), safe="")
    if (getattr(exc, "headers", None) or {}).get("X-MFA-Required"):
        return RedirectResponse(f"/login/2fa?next={target}", status_code=303)
    return RedirectResponse(f"/login?next={target}", status_code=303)


@app.get("/healthz")
def health(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "publish_enabled": settings.publish_enabled, "paid_jobs_enabled": settings.paid_jobs_enabled}


@app.get("/terms", response_class=HTMLResponse)
def terms(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "terms.html", {"request": request})


@app.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "privacy.html", {"request": request})


@app.get("/tiktokDNEepLrDLh4SgEN8VZPDcTcL09iuTuaj.txt", response_class=PlainTextResponse)
def tiktok_domain_verification():
    path = root / "static" / "tiktokDNEepLrDLh4SgEN8VZPDcTcL09iuTuaj.txt"
    if not path.is_file():
        raise HTTPException(404)
    return PlainTextResponse(path.read_text(encoding="utf-8"), media_type="text/plain", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/review") -> HTMLResponse:
    return templates.TemplateResponse(request, "login.html", {"request": request, "app_name": settings.app_name, "error": None, "next": safe_next(next)})


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/review"), db: Session = Depends(get_db)):
    next = safe_next(next)
    client = request.client.host if request.client else "unknown"
    key = f"{client}:{username}"
    now = time.monotonic()
    login_attempts[key] = [stamp for stamp in login_attempts.get(key, []) if now - stamp < 300]
    ip_key = f"ip:{client}"
    login_attempts[ip_key] = [stamp for stamp in login_attempts.get(ip_key, []) if now - stamp < 300]
    if len(login_attempts[key]) >= 5 or len(login_attempts[ip_key]) >= 20:
        return templates.TemplateResponse(request, "login.html", {"request": request, "app_name": settings.app_name, "error": "For mange forsøg. Prøv igen om fem minutter.", "next": next}, status_code=429)
    user = db.query(AuthUser).filter(AuthUser.username == username).first()
    try:
        if not user:
            hasher.verify("$argon2id$v=19$m=65536,t=3,p=4$QY2i6upG8NkqT0YmfG8m0w$0op42hVt1zByHvlUk6Jyyk2zQX8E3fY1p7hCSj0c4j8", password)
            raise VerifyMismatchError
        hasher.verify(user.password_hash, password)
    except (VerificationError, VerifyMismatchError):
        login_attempts[key].append(now)
        login_attempts[ip_key].append(now)
        return templates.TemplateResponse(request, "login.html", {"request": request, "app_name": settings.app_name, "error": "Forkert brugernavn eller password.", "next": next}, status_code=401)
    if user.totp_enabled:
        pending = AuthSession(id=secrets.token_urlsafe(32), user_id=user.id, csrf_token=secrets.token_urlsafe(32), expires_at=datetime.now(timezone.utc) + timedelta(minutes=5), mfa_pending=True)
        db.add(pending)
        db.commit()
        response = RedirectResponse(f"/login/2fa?next={quote(next, safe='')}", status_code=303)
        _set_session_cookie(response, pending.id, 5)
        return response
    if settings.require_totp:
        return templates.TemplateResponse(request, "login.html", {"request": request, "app_name": settings.app_name, "error": "Denne konto kræver 2-faktor-login, som ikke er sat op. Sæt det op fra et godkendt netværk.", "next": next}, status_code=403)
    session = AuthSession(id=secrets.token_urlsafe(32), user_id=user.id, csrf_token=secrets.token_urlsafe(32), expires_at=datetime.now(timezone.utc) + timedelta(minutes=settings.session_ttl_minutes))
    db.add(session)
    db.commit()
    response = RedirectResponse(next, status_code=303)
    _set_session_cookie(response, session.id, settings.session_ttl_minutes)
    return response


def _pending_session(request: Request, db: Session) -> AuthSession:
    session = current_session(request, db)
    if not session or not session.mfa_pending:
        raise HTTPException(status_code=401)
    return session


@app.get("/login/2fa", response_class=HTMLResponse)
def login_second_factor_page(request: Request, next: str = "/review", db: Session = Depends(get_db)) -> HTMLResponse:
    session = _pending_session(request, db)
    return templates.TemplateResponse(request, "login_2fa.html", {"request": request, "app_name": settings.app_name, "error": None, "next": safe_next(next), "csrf_token": session.csrf_token})


@app.post("/login/2fa")
def login_second_factor(request: Request, code: str = Form(...), csrf_token: str = Form(...), next: str = Form("/review"), db: Session = Depends(get_db)):
    from app.pipeline import totp

    next = safe_next(next)
    pending = _pending_session(request, db)
    if not secrets.compare_digest(csrf_token, pending.csrf_token):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    key = f"2fa:{pending.user_id}"
    now = time.monotonic()
    login_attempts[key] = [stamp for stamp in login_attempts.get(key, []) if now - stamp < 300]
    if len(login_attempts[key]) >= 5:
        return templates.TemplateResponse(request, "login_2fa.html", {"request": request, "app_name": settings.app_name, "error": "For mange forsøg. Prøv igen om fem minutter.", "next": next, "csrf_token": pending.csrf_token}, status_code=429)
    user = db.get(AuthUser, pending.user_id)
    step = totp.verify(totp.decrypt_secret(user.totp_secret_encrypted), code, user.totp_last_step) if user and user.totp_secret_encrypted else None
    used_recovery = False
    if step is None and user:
        remaining = totp.use_recovery_code(list(user.recovery_codes_json or []), code)
        if remaining is not None:
            user.recovery_codes_json = remaining
            used_recovery = True
    if step is None and not used_recovery:
        login_attempts[key].append(now)
        return templates.TemplateResponse(request, "login_2fa.html", {"request": request, "app_name": settings.app_name, "error": "Forkert kode.", "next": next, "csrf_token": pending.csrf_token}, status_code=401)
    if step is not None:
        user.totp_last_step = step
    db.delete(pending)
    session = AuthSession(id=secrets.token_urlsafe(32), user_id=user.id, csrf_token=secrets.token_urlsafe(32), expires_at=datetime.now(timezone.utc) + timedelta(minutes=settings.session_ttl_minutes))
    db.add(session)
    db.add(AuditEvent(actor=user.username, action="LOGIN_2FA_RECOVERY_CODE" if used_recovery else "LOGIN_2FA", entity_type="auth_user", entity_id=str(user.id), details_json={"recovery_codes_left": len(user.recovery_codes_json or [])}))
    db.commit()
    response = RedirectResponse(next, status_code=303)
    _set_session_cookie(response, session.id, settings.session_ttl_minutes)
    return response


@app.get("/account/security", response_class=HTMLResponse)
def account_security(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    from app.pipeline import totp

    user = auth[0]
    setup = None
    if not user.totp_enabled:
        try:
            if not user.totp_secret_encrypted:
                user.totp_secret_encrypted = totp.encrypt_secret(totp.new_secret())
                db.commit()
            setup = _setup_view(user)
        except ValueError as exc:
            setup = {"error": str(exc)}
    return render(request, "account_security.html", db, auth, setup=setup, recovery_codes=None, require_totp=settings.require_totp, recovery_left=len(user.recovery_codes_json or []), enable_error=None)


def _setup_view(user: AuthUser) -> dict:
    from app.pipeline import totp

    secret = totp.decrypt_secret(user.totp_secret_encrypted)
    uri = totp.provisioning_uri(user.username, secret)
    return {"key": totp.grouped(secret), "uri": uri, "qr_svg": totp.qr_svg(uri), "server_time_utc": datetime.now(timezone.utc).strftime("%H:%M:%S")}


@app.post("/account/2fa/enable")
def enable_two_factor(request: Request, code: str = Form(...), db: Session = Depends(get_db), auth=Depends(csrf_check)):
    from app.pipeline import totp

    user = auth[0]
    if user.totp_enabled or not user.totp_secret_encrypted:
        raise HTTPException(409, "2-faktor er allerede slået til eller ikke klargjort")
    # Enrolment tolerates +/- 60 s clock difference between phone and server.
    step = totp.verify(totp.decrypt_secret(user.totp_secret_encrypted), code, window=2)
    if step is None:
        error = "Koden passede ikke. Scan QR-koden igen (slet først den gamle SoMe-maskinen-konto i appen), eller tjek at telefonens ur stilles automatisk."
        response = render(request, "account_security.html", db, auth, setup=_setup_view(user), recovery_codes=None, require_totp=settings.require_totp, recovery_left=0, enable_error=error)
        response.status_code = 422
        return response
    codes, hashes = totp.new_recovery_codes()
    user.totp_enabled = True
    user.totp_last_step = step
    user.recovery_codes_json = hashes
    db.add(AuditEvent(actor=user.username, action="TOTP_ENABLED", entity_type="auth_user", entity_id=str(user.id), details_json={}))
    db.commit()
    return render(request, "account_security.html", db, auth, setup=None, recovery_codes=codes, require_totp=settings.require_totp, recovery_left=len(hashes))


@app.post("/account/2fa/reset")
def reset_two_factor_setup(db: Session = Depends(get_db), auth=Depends(csrf_check)):
    """New key before enrolment (e.g. the old one was typed wrong). Not possible once 2FA is on."""
    from app.pipeline import totp

    user = auth[0]
    if user.totp_enabled:
        raise HTTPException(409, "2-faktor er allerede slået til")
    user.totp_secret_encrypted = totp.encrypt_secret(totp.new_secret())
    db.commit()
    return RedirectResponse("/account/security?reset=1", status_code=303)


@app.post("/account/2fa/disable")
def disable_two_factor(code: str = Form(...), db: Session = Depends(get_db), auth=Depends(csrf_check)):
    from app.pipeline import totp

    user = auth[0]
    if settings.require_totp:
        raise HTTPException(409, "2-faktor er påkrævet på denne server og kan ikke slås fra her")
    if not user.totp_enabled or totp.verify(totp.decrypt_secret(user.totp_secret_encrypted), code, user.totp_last_step) is None:
        raise HTTPException(422, "Koden passede ikke")
    user.totp_enabled = False
    user.totp_secret_encrypted = None
    user.totp_last_step = None
    user.recovery_codes_json = []
    db.add(AuditEvent(actor=user.username, action="TOTP_DISABLED", entity_type="auth_user", entity_id=str(user.id), details_json={}))
    db.commit()
    return RedirectResponse("/account/security", status_code=303)


@app.post("/logout")
def logout(request: Request, db: Session = Depends(get_db), auth=Depends(csrf_check)):
    db.delete(auth[1])
    db.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("some_session")
    return response


@app.get("/")
def home():
    return RedirectResponse("/dashboard")


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    status_counts = {status: count for status, count in db.query(VideoVersion.status, func.count(VideoVersion.id)).group_by(VideoVersion.status).all()}
    metric_totals = {name: value for name, value in db.query(MetricSnapshot.metric_name, func.sum(MetricSnapshot.metric_value)).filter(MetricSnapshot.is_demo.is_(False), MetricSnapshot.metric_name.in_(["views", "likes", "comments", "shares"])).group_by(MetricSnapshot.metric_name).all()}
    latest_jobs = db.query(Job).order_by(Job.updated_at.desc()).limit(8).all()
    latest_learning = db.get(Setting, "learning_model")
    awaiting = db.query(VideoVersion).filter(VideoVersion.status == "AWAITING_OWNER").order_by(VideoVersion.updated_at.desc()).limit(3).all()
    review_cards = [make_review_card(db, video) for video in awaiting]
    return render(request, "dashboard.html", db, auth, status_counts=status_counts, metric_totals=metric_totals, latest_jobs=latest_jobs, latest_learning=latest_learning, review_cards=review_cards)


@app.get("/opportunities", response_class=HTMLResponse)
def opportunities(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    topics = db.query(Topic).order_by(Topic.created_at.desc()).all()
    return render(request, "opportunities.html", db, auth, topics=topics)


@app.get("/drafts", response_class=HTMLResponse)
def drafts(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    scripts = db.query(Script).order_by(Script.created_at.desc()).limit(200).all()
    topics = {topic.id: topic for topic in db.query(Topic).filter(Topic.id.in_([script.topic_id for script in scripts])).all()} if scripts else {}
    videos = db.query(VideoVersion).order_by(VideoVersion.created_at.desc()).all()
    latest_video_by_script = {}
    for video in videos:
        latest_video_by_script.setdefault(video.script_id, video)
    return render(request, "drafts.html", db, auth, scripts=scripts, topics=topics, latest_video_by_script=latest_video_by_script)


@app.get("/queue", response_class=HTMLResponse)
def queue(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    videos = db.query(VideoVersion).order_by(VideoVersion.created_at.desc()).all()
    return render(request, "queue.html", db, auth, videos=videos)


def make_review_card(db: Session, video: VideoVersion) -> dict:
    topic = db.get(Topic, video.topic_id)
    real_ratio = video.manifest_json.get("real_media_ratio")
    return {
        "video": video,
        "post": post_view(video.post_json, topic.title if topic else f"Version {video.id}"),
        "platform": preferred_platform(video),
        "real_media_percent": round(real_ratio * 100, 1) if real_ratio is not None else None,
    }


def destination_options(db: Session) -> list[dict]:
    youtube = db.get(Setting, "youtube_connection")
    meta = db.get(Setting, "meta_connection")
    tiktok = db.get(Setting, "tiktok_connection")
    youtube_state = youtube.value_json if youtube else {}
    meta_state = meta.value_json if meta else {}
    tiktok_state = tiktok.value_json if tiktok else {}
    definitions = [
        ("youtube", youtube_state.get("channel_id", ""), youtube_state.get("channel_title") or "YouTube-konto ikke forbundet"),
        ("instagram", meta_state.get("instagram_account_id") or settings.meta_instagram_account_id, f"@{meta_state['instagram_username']}" if meta_state.get("instagram_username") else "Instagram-konto ikke forbundet"),
        ("tiktok", tiktok_open_id() or tiktok_state.get("open_id", ""), tiktok_state.get("display_name") or "TikTok-konto ikke forbundet"),
        ("facebook", meta_state.get("facebook_page_id") or settings.meta_page_id, meta_state.get("facebook_page_name") or "Facebook-side ikke forbundet"),
        ("facebook_feed", meta_state.get("facebook_page_id") or settings.meta_page_id, meta_state.get("facebook_page_name") or "Facebook-side ikke forbundet"),
    ]
    return [
        {
            "value": platform,
            "label": platform_label(platform),
            "account": account or "",
            "account_label": account_label,
        }
        for platform, account, account_label in definitions
    ]


def selected_destination(db: Session, platform: str) -> dict:
    option = next((item for item in destination_options(db) if item["value"] == platform), None)
    if not option:
        raise ApprovalError("unsupported_platform")
    return option


@app.get("/review", response_class=HTMLResponse)
def review_list(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    filter_name = request.query_params.get("status", "awaiting")
    status_filters = {
        "awaiting": ["AWAITING_OWNER"],
        "rejected": ["REJECTED"],
        "approved": ["APPROVED", "SCHEDULED", "PUBLISHING", "PUBLISHED"],
        "all": ["AWAITING_OWNER", "APPROVED", "REJECTED", "SCHEDULED", "PUBLISHING", "PUBLISHED"],
    }
    if filter_name not in status_filters:
        filter_name = "awaiting"
    videos = db.query(VideoVersion).filter(VideoVersion.status.in_(status_filters[filter_name])).order_by(VideoVersion.updated_at.desc()).limit(100).all()
    counts = {status: count for status, count in db.query(VideoVersion.status, func.count(VideoVersion.id)).group_by(VideoVersion.status).all()}
    cards = [make_review_card(db, video) for video in videos]
    return render(request, "review.html", db, auth, cards=cards, filter=filter_name, counts=counts)


@app.get("/review/{video_id}", response_class=HTMLResponse)
def review_detail(video_id: int, request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    video = db.get(VideoVersion, video_id)
    if not video:
        raise HTTPException(404)
    topic = db.get(Topic, video.topic_id)
    evidence = {}
    for name in ("claims.json", "rights.json", "checks.json", "media_composition.json"):
        path = Path(video.output_dir) / name
        if path.exists():
            try:
                evidence[name] = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                evidence[name] = {"error": "unreadable_or_invalid_evidence"}
    selected_platform = preferred_platform(video)
    platforms = destination_options(db)
    tiktok_creator = tiktok_creator_view(db) if video.status == "AWAITING_OWNER" and "tiktok" in ((video.features_json or {}).get("allowed_platforms") or ["tiktok"]) else {"available": False, "error": "not_requested"}
    selected = selected_destination(db, selected_platform)
    latest_rejection = db.query(Review).filter(Review.video_version_id == video.id, Review.decision == "REJECTED").order_by(Review.created_at.desc(), Review.id.desc()).first()
    latest_approval = db.query(Review).filter(Review.video_version_id == video.id, Review.decision == "APPROVED").order_by(Review.created_at.desc(), Review.id.desc()).first()
    revision_job = next((job for job in db.query(Job).filter(Job.kind == "revise_post").order_by(Job.created_at.desc()).limit(100).all() if job.payload.get("video_id") == video.id), None)
    publication_jobs = [job for job in db.query(Job).filter(Job.kind == "publish").order_by(Job.created_at.desc()).limit(100).all() if job.payload.get("video_id") == video.id]
    revisions = [item for item in db.query(VideoVersion).filter(VideoVersion.topic_id == video.topic_id).order_by(VideoVersion.created_at.desc()).all() if item.features_json.get("revision_of") == video.id]
    try:
        suggested_slot = danish_when(next_slot(db, video)) if video.status == "AWAITING_OWNER" else None
    except ValueError:
        suggested_slot = None
    return render(
        request,
        "review_detail.html",
        db,
        auth,
        video=video,
        topic=topic,
        post=post_view(video.post_json, topic.title if topic else ""),
        evidence=evidence,
        platforms=platforms,
        selected_platform=selected_platform,
        selected_account=selected["account"],
        selected_account_label=selected["account_label"],
        latest_rejection=latest_rejection,
        latest_approval=latest_approval,
        revision_job=revision_job,
        publication_jobs=publication_jobs,
        revisions=revisions,
        rejection_categories=[(key, CATEGORY_LABELS[key]) for key in REJECTION_CATEGORIES],
        post_variants=all_variants(video.post_json, topic.title if topic else ""),
        sources_comment=sources_comment(video),
        ai_label_defaults=AI_LABEL_DEFAULTS,
        ai_label_api=AI_LABEL_API,
        tiktok_creator=tiktok_creator,
        feed=feed_variant(video),
        feed_option=next((item for item in platforms if item["value"] == "facebook_feed" and item["account"]), None),
        vertical=(video.features_json or {}).get("aspect_ratio") == "9:16",
        approved_platforms=[item["platform"] for item in ((latest_approval.digest_json or {}).get("destinations") or [])] if latest_approval else [],
        tiktok_direct_post_eligible=all((settings.tiktok_direct_post_enabled, settings.tiktok_direct_post_reviewed, settings.tiktok_direct_post_consent_confirmed)),
        tiktok_consent={"music": MUSIC_CONSENT, "branded": BRANDED_CONSENT, "music_url": MUSIC_USAGE_URL, "branded_url": BRANDED_CONTENT_URL},
        rejection_needs_new_production=requires_new_production(((latest_rejection.digest_json or {}) if latest_rejection else {}).get("rejection_categories", [])),
        suggested_slot=suggested_slot,
        release_kind=kind_of(video),
    )


@app.post("/review/{video_id}/approve")
def approve_video(
    video_id: int,
    request: Request,
    platform: str = Form(""),
    platforms: list[str] | None = Form(None),
    account: str = Form(""),
    visibility: str = Form("public"),
    publish_at: str = Form(""),
    publish_mode: str = Form(""),
    watched: bool = Form(False),
    ai_labels: list[str] | None = Form(None),
    ai_labels_present: bool = Form(False),
    tiktok_privacy_level: str = Form(""),
    tiktok_allow_comment: bool = Form(False),
    tiktok_allow_duet: bool = Form(False),
    tiktok_allow_stitch: bool = Form(False),
    tiktok_commercial_disclosure: bool = Form(False),
    tiktok_brand_organic: bool = Form(False),
    tiktok_brand_content: bool = Form(False),
    db: Session = Depends(get_db),
    auth=Depends(csrf_check),
):
    video = db.get(VideoVersion, video_id)
    if not video:
        raise HTTPException(404)
    selected = platforms or ([platform] if platform else [preferred_platform(video)])
    destinations = []
    try:
        # publish_mode: "auto" = next free release slot (app/pipeline/release_slots.py), "at" = the owner's own time,
        # "now" = at once. An empty mode keeps the old behaviour (publish_at if given, else at once).
        if publish_mode not in ("", "auto", "at", "now"):
            raise ApprovalError("invalid_publish_mode")
        if publish_mode == "auto":
            try:
                scheduled_at = next_slot(db, video).isoformat()
            except ValueError as exc:
                raise ApprovalError(str(exc)) from exc
        elif publish_mode == "now":
            scheduled_at = None
        else:
            if publish_mode == "at" and not publish_at:
                raise ApprovalError("publication_time_required")
            scheduled_at = normalize_publish_at(publish_at)
        tiktok_options = None
        if "tiktok" in selected:
            if not all((settings.tiktok_direct_post_enabled, settings.tiktok_direct_post_reviewed, settings.tiktok_direct_post_consent_confirmed)):
                raise ApprovalError("tiktok_direct_post_not_eligible")
            tiktok_options = tiktok_from_form(tiktok_privacy_level, tiktok_allow_comment, tiktok_allow_duet, tiktok_allow_stitch, tiktok_commercial_disclosure, tiktok_brand_organic, tiktok_brand_content)
            # Re-check against the creator's live TikTok settings, not only what the page showed.
            creator = tiktok_creator_view(db)
            if not creator.get("available"):
                raise ApprovalError(creator.get("error") or "tiktok_creator_info_unavailable")
            problems = tiktok_creator_mismatches(tiktok_options, creator["raw"], video.duration_seconds)
            if problems:
                raise ApprovalError(problems[0])
        # The page's hidden "account" field always holds the PREFERRED platform's account (e.g. the YouTube channel id),
        # so it may only be used for that platform. Every other destination uses its own connected account.
        preferred = preferred_platform(video)
        for selected_platform in selected:
            option = selected_destination(db, selected_platform)
            form_account = account.strip() if selected_platform == preferred else ""
            destination_account = option["account"] or form_account
            if not destination_account:
                raise ApprovalError("connected_account_required")
            destinations.append({
                "platform": selected_platform,
                "account": destination_account,
                "visibility": visibility if selected_platform == "youtube" else "public",
                "publish_at": scheduled_at,
                "digest_version": 2,
                "ai_label": (selected_platform in (ai_labels or [])) if ai_labels_present else None,
                **({"tiktok": tiktok_options} if selected_platform == "tiktok" else {}),
            })
        review = approve_destinations(db, video, auth[0].username, destinations, watched)
        jobs = enqueue_publication_jobs(db, review)
    except ApprovalError as exc:
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse(f"/review/{video_id}?approved=1&queued={len(jobs)}", status_code=303)


@app.post("/review/{video_id}/add-destination")
def add_destination(video_id: int, platforms: list[str] | None = Form(None), watched: bool = Form(False), ai_labels: list[str] | None = Form(None), db: Session = Depends(get_db), auth=Depends(csrf_check)):
    """Owner adds a destination to an already published video (today: the 4:5 Facebook feed post)."""
    video = db.get(VideoVersion, video_id)
    if not video:
        raise HTTPException(404)
    try:
        added = []
        for platform in platforms or []:
            if platform != "facebook_feed":
                raise ApprovalError("only_facebook_feed_can_be_added_after_publication")
            option = selected_destination(db, platform)
            if not option["account"]:
                raise ApprovalError("connected_account_required")
            added.append({"platform": platform, "account": option["account"], "visibility": "public", "publish_at": None, "digest_version": 2, "ai_label": platform in (ai_labels or [])})
        review = approve_additional_destinations(db, video, auth[0].username, added, watched)
        jobs = enqueue_publication_jobs(db, review, only=added)
    except ApprovalError as exc:
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse(f"/review/{video_id}?approved=1&queued={len(jobs)}", status_code=303)


@app.post("/review/{video_id}/reject")
def reject_video(video_id: int, note: str = Form(""), categories: list[str] | None = Form(None), db: Session = Depends(get_db), auth=Depends(csrf_check)):
    video = db.get(VideoVersion, video_id)
    note = note.strip()
    if not video or video.status != "AWAITING_OWNER":
        raise HTTPException(409)
    if len(note) < 3:
        raise HTTPException(422, "Skriv kort hvad der skal rettes")
    transition(video, "REJECTED", auth[0].username)
    selected = normalize_categories(categories)
    db.add(Review(video_version_id=video.id, decision="REJECTED", reviewer=auth[0].username, note=note[:2000], digest_json={"rejection_categories": selected, "requires_new_production": requires_new_production(selected)}))
    db.commit()
    return RedirectResponse(f"/review/{video_id}?rejected=1", status_code=303)


@app.post("/review/{video_id}/revise")
def revise_video(video_id: int, db: Session = Depends(get_db), auth=Depends(csrf_check)):
    video = db.get(VideoVersion, video_id)
    if not video or video.status != "REJECTED":
        raise HTTPException(409, "Kun afviste opslag kan rettes")
    rejection = db.query(Review).filter(Review.video_version_id == video.id, Review.decision == "REJECTED").order_by(Review.created_at.desc(), Review.id.desc()).first()
    if not rejection:
        raise HTTPException(409, "Afvisning med kommentar mangler")
    if requires_new_production((rejection.digest_json or {}).get("rejection_categories", [])):
        raise HTTPException(409, "Afvisningen gælder video, stemme, klip, fakta, thumbnail eller tempo. Det kræver en ny produktion, ikke en tekstrettelse.")
    job, _created = enqueue(db, "revise_post", {"video_id": video.id, "review_id": rejection.id}, f"post-revision:{video.id}:{rejection.id}", max_attempts=2)
    if job.status == "FAILED":
        job.status = "QUEUED"
        job.attempts = 0
        job.error_code = None
        job.due_at = datetime.now(timezone.utc)
        db.commit()
    return RedirectResponse(f"/review/{video_id}?revision=queued", status_code=303)


@app.get("/media/{video_id}/{name}")
def protected_media(video_id: int, name: str, db: Session = Depends(get_db), auth=Depends(require_user)):
    if name not in {"video.mp4", "narration.wav", "thumbnail.jpg", "storyboard.jpg", "captions.srt", "feed_4x5.mp4", "feed_thumbnail.jpg"}:
        raise HTTPException(404)
    video = db.get(VideoVersion, video_id)
    if not video:
        raise HTTPException(404)
    path = Path(video.output_dir) / name
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@app.post("/media/{video_id}/sign")
def sign_media(video_id: int, platform: str = Form(...), account: str = Form(...), db: Session = Depends(get_db), auth=Depends(csrf_check)):
    video = db.get(VideoVersion, video_id)
    if not video:
        raise HTTPException(404)
    try:
        link = create_link(db, video, platform, account)
    except SignedMediaError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"url": link, "expires_in_seconds": settings.signed_media_ttl_seconds}


@app.get("/public-media/{token}")
def public_signed_media(token: str, db: Session = Depends(get_db)):
    try:
        path = resolve_link(db, token)
    except SignedMediaError as exc:
        raise HTTPException(410, str(exc)) from exc
    if not path.exists():
        raise HTTPException(404)
    media_type = "image/jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "video/mp4"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=60", "X-Content-Type-Options": "nosniff"})


@app.get("/export/{video_id}/{platform}")
def export(video_id: int, platform: str, db: Session = Depends(get_db), auth=Depends(require_user)):
    video = db.get(VideoVersion, video_id)
    if not video:
        raise HTTPException(404)
    path = manual_export(video, platform, settings.data_dir)
    return FileResponse(path, filename=path.name, headers={"Cache-Control": "private, no-store"})


@app.get("/calendar", response_class=HTMLResponse)
def calendar(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    publications = db.query(Publication).order_by(Publication.scheduled_at.desc().nullslast()).all()
    plan = [{**row, "when": danish_when(row["at"])} for row in upcoming(db)]
    return render(request, "calendar.html", db, auth, publications=publications, plan=plan)


@app.get("/results", response_class=HTMLResponse)
def results(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    metrics = db.query(MetricSnapshot).order_by(MetricSnapshot.collected_at.desc()).limit(200).all()
    return render(request, "results.html", db, auth, metrics=metrics)


@app.get("/learnings", response_class=HTMLResponse)
def learnings(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    models = [item for item in (db.get(Setting, "learning_model"), db.get(Setting, "learning_model_demo")) if item]
    reports = []
    report_dir = settings.data_dir / "reports"
    if report_dir.is_dir():
        for path in sorted(report_dir.glob("learning-*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:20]:
            try:
                reports.append({"name": path.name, "data": json.loads(path.read_text(encoding="utf-8"))})
            except (json.JSONDecodeError, OSError):
                reports.append({"name": path.name, "data": {"error": "unreadable_or_invalid_report"}})
    return render(request, "learnings.html", db, auth, models=models, reports=reports)


@app.get("/economy", response_class=HTMLResponse)
def economy(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    costs = db.query(Cost).order_by(Cost.created_at.desc()).all()
    return render(request, "economy.html", db, auth, costs=costs, monthly_budget=settings.monthly_ai_budget_dkk)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    safe = {"DRY_RUN": settings.dry_run, "PUBLISH_ENABLED": settings.publish_enabled, "PAID_JOBS_ENABLED": settings.paid_jobs_enabled, "APP_TIMEZONE": settings.app_timezone, "MONTHLY_AI_BUDGET_DKK": settings.monthly_ai_budget_dkk, "MAX_JOB_AI_COST_DKK": settings.max_job_ai_cost_dkk}
    capabilities = {"youtube_publish": YouTubePublisher().capabilities(db), "instagram_publish": InstagramPublisher().capabilities(db), "facebook_publish": FacebookPublisher().capabilities(db), "tiktok_publish": TikTokPublisher().capabilities(db), "youtube_research": YouTubeAdapter().capabilities()}
    voice_profiles = {
        "production": {"provider": "elevenlabs", "gaming_voice_id_configured": bool(settings.elevenlabs_gaming_voice_id), "ai_voice_id_configured": bool(settings.elevenlabs_ai_voice_id), "avatar_required": False},
        "demo_only": {"provider": settings.demo_voice_provider, "preset": settings.demo_voice_preset, "publishable": False},
        "elevenlabs": {"configured": bool(settings.elevenlabs_api_key and settings.elevenlabs_voice_id), "voice_id_configured": bool(settings.elevenlabs_voice_id), "verified_price_configured": settings.elevenlabs_cost_per_1000_chars_dkk > 0 and bool(settings.elevenlabs_pricing_verified_at), "voice_rights_confirmed": settings.elevenlabs_voice_rights_confirmed, "paid_jobs_enabled": settings.paid_jobs_enabled},
    }
    return render(request, "settings.html", db, auth, safe_settings=safe, capabilities=capabilities, voice_profiles=voice_profiles)


@app.get("/operations", response_class=HTMLResponse)
def operations(request: Request, db: Session = Depends(get_db), auth=Depends(require_user)):
    from app.pipeline.alerts import channels_configured, collect_alerts
    from app.pipeline.jobs import can_retry
    from app.pipeline.ops import ops_metrics

    running = db.query(Job).filter(Job.status.in_(["RUNNING", "QUEUED"])).order_by(Job.due_at).limit(50).all()
    failed = db.query(Job).filter(Job.status == "FAILED").order_by(Job.updated_at.desc()).limit(50).all()
    account_status = db.get(Setting, "account_status")
    plans_root = settings.data_dir / "media-plans"
    media_plans = sorted(str(path.relative_to(plans_root)) for path in plans_root.glob("**/*.json") if path.name != "editorial-packet.json") if plans_root.is_dir() else []
    topics = db.query(Topic).order_by(Topic.created_at.desc()).limit(50).all()
    from app.pipeline.owner_workflow import OWNER_STEPS, owner_time_report

    return render(request, "operations.html", db, auth, owner_steps=OWNER_STEPS, owner_time=owner_time_report(db), running=running, failed=[(job, can_retry(job)) for job in failed], alerts=collect_alerts(db), channels=channels_configured(), accounts=(account_status.value_json if account_status else {}), metrics=ops_metrics(db), media_plans=media_plans, topics=topics)


@app.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, db: Session = Depends(get_db), auth=Depends(csrf_check)):
    from app.pipeline.jobs import retry_failed

    try:
        retry_failed(db, job_id, auth[0].username)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse("/operations?retried=1", status_code=303)


@app.post("/jobs/produce")
def queue_production(topic_id: int = Form(...), media_plan: str = Form(...), live: bool = Form(False), db: Session = Depends(get_db), auth=Depends(csrf_check)):
    root = (settings.data_dir / "media-plans").resolve()
    plan = (root / media_plan).resolve()
    if root not in plan.parents or not plan.is_file():
        raise HTTPException(422, "Medieplanen skal ligge under data/media-plans")
    if not db.get(Topic, topic_id):
        raise HTTPException(404)
    job, _created = enqueue(db, "produce", {"topic_id": topic_id, "media_plan": str(plan.relative_to(root)), "dry_run": not live, "requested_by": auth[0].username}, f"produce:{topic_id}:{plan.relative_to(root)}:{'live' if live else 'demo'}:{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}", max_attempts=1)
    return RedirectResponse(f"/operations?queued={job.id}", status_code=303)


@app.post("/timelog")
def add_timelog(story_key: str = Form(...), step: str = Form(...), minutes: float = Form(...), note: str = Form(""), db: Session = Depends(get_db), auth=Depends(csrf_check)):
    from app.pipeline.owner_workflow import log_owner_time

    try:
        log_owner_time(db, story_key, step, minutes, note)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse("/operations?timelog=1", status_code=303)


@app.post("/accounts/check")
def check_accounts(db: Session = Depends(get_db), auth=Depends(csrf_check)):
    enqueue(db, "account_probe", {"requested_by": auth[0].username}, f"account_probe:manual:{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}")
    return RedirectResponse("/operations?accounts=queued", status_code=303)


@app.post("/pause")
def pause_all(db: Session = Depends(get_db), auth=Depends(csrf_check)):
    set_pause(db, True, auth[0].username)
    return RedirectResponse("/settings", status_code=303)


@app.post("/resume")
def resume_all(db: Session = Depends(get_db), auth=Depends(csrf_check)):
    set_pause(db, False, auth[0].username)
    return RedirectResponse("/settings", status_code=303)
