#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""우리동네 댕냥자랑 — 독립 실행 백엔드 (Flask + PostgreSQL/SQLite + Supabase Storage).

피클(Pickle) 내부 환경에 의존하지 않고 단독으로 실행되는 서버입니다. 같은 폴더의
`../www` 정적 파일(웹 프론트엔드)을 함께 서빙하므로, 이 파일 하나만 띄우면
웹 버전이 바로 동작하고 Capacitor 안드로이드 앱도 같은 API 를 바라봅니다.

실행
  pip install -r requirements.txt
  python app.py                      # http://0.0.0.0:5057
  PORT=8000 ADMIN_TOKEN=... python app.py

환경 변수
  PORT          수신 포트 (기본 5057)
  HOST          바인딩 주소 (기본 0.0.0.0)
  DATA_DIR      SQLite·업로드 보관 폴더 (기본 server/data)
  WEB_DIR       정적 파일 폴더 (기본 ../www)
  ADMIN_TOKEN   관리자 모드 암호. 비어 있으면 광고/신고/문의 관리 API 가 모두 잠깁니다.
  CORS_ORIGINS  허용 오리진(쉼표 구분, 기본 *)
  DATABASE_URL  PostgreSQL 연결 문자열(postgresql://...). 설정 시 PostgreSQL 사용,
                미설정 시 기존 로컬 SQLite(pettown.db)로 동작합니다.
  SUPABASE_URL  Supabase 프로젝트 URL (https://xxx.supabase.co).
  SUPABASE_SERVICE_ROLE_KEY  Supabase secret(service_role) 키. SUPABASE_URL 과 함께
                설정되면 업로드 파일을 Supabase Storage 버킷에 영구 보관합니다.
  SUPABASE_BUCKET  Storage 버킷 이름 (기본 pet-media)

Routes under /api/:
  GET  /api/health                     서버 상태
  GET  /api/load                       공개 데이터(지역·게시물·댓글·광고)
  GET  /api/mine                       내 좋아요 / 내 댓글
  GET  /api/profile                    내 닉네임 조회
  POST /api/profile                    내 닉네임 저장 {nickname}
  POST /api/posts/<id>/like            좋아요 토글
  POST /api/posts/<id>/report          게시물 신고(이용자)
  DELETE /api/posts/<id>               내 글 삭제(또는 관리자)
  GET  /api/posts/<id>/comments        댓글 조회
  POST /api/posts/<id>/comments        댓글 작성
  DELETE /api/comments/<id>            내 댓글 삭제
  POST /api/posts                      글 작성(자랑 / 정보)
  POST /api/regions                    동 직접 추가
  POST /api/uploads/start              업로드 시작
  POST /api/uploads/<uid>/chunks/<i>   조각 업로드(원본 바이너리 또는 {"b64": ...})
  POST /api/uploads/<uid>/complete     업로드 완료 → media
  GET  /api/media/<mid>?i=<i>          미디어 조각 서빙
  POST /api/inquiries                  광고 문의 접수(이용자)
  POST /api/ads                        광고 등록(관리자)
  PATCH/DELETE /api/ads/<id>           광고 수정/삭제(관리자)
  POST /api/ads/<id>/click             광고 클릭 수 집계
  GET  /api/admin/check                관리자 암호 확인 + 운영 요약
  GET  /api/reports                    신고 목록(관리자)
  GET  /api/inquiries                  광고 문의 목록(관리자)

이용자 구분은 로그인 없이 기기별 익명 ID 로 합니다. 앱이 보내는
`X-User`(또는 `Authorization: Bearer <id>`) 헤더가 그 ID 이고,
닉네임은 `X-Nickname` 헤더 또는 POST /api/profile 로 저장합니다.
"""
import base64
import hmac
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote

from flask import Flask, Response, jsonify, request, send_from_directory

app = Flask(__name__)

KST = timezone(timedelta(hours=9))
CHUNK_SIZE = 160 * 1024
MAX_SIZES = {"image": 2 * 1024 * 1024, "video": 8 * 1024 * 1024, "cover": 256 * 1024}
PET_TYPES = ["dog", "cat", "small", "exotic", "etc"]
INFO_CATS = ["강아지", "고양이", "기타"]
INFO_TOPICS = ["산책", "사료·간식", "동물병원", "훈련", "기타"]
DEFAULT_REGION = "경기도 시흥시 능곡동"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(BASE_DIR)
WEB_DIR = os.environ.get("WEB_DIR") or os.path.join(PROJECT_DIR, "www")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "").strip()
CORS_ORIGINS = [o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()]
# 영구 저장소: DATABASE_URL 이 설정되면 PostgreSQL, 아니면 기존 SQLite 를 그대로 씁니다.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
USE_POSTGRES = DATABASE_URL.startswith("postgresql://")
# 파일 저장소: SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY 가 있으면 Supabase Storage 사용
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
SUPABASE_BUCKET = os.environ.get("SUPABASE_BUCKET", "pet-media").strip() or "pet-media"
# 첫 실행 때 예시 동네·게시물·광고를 채울지 (운영 시작 시 0 으로 두면 빈 앱으로 시작)
SEED_DEMO = os.environ.get("SEED_DEMO", "1").strip().lower() not in ("0", "false", "no", "off")

# 업로드 요청 본문 상한(조각 160KB + 여유). 초과분은 Flask 가 413 으로 막습니다.
app.config["MAX_CONTENT_LENGTH"] = CHUNK_SIZE + 64 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT
);
CREATE TABLE IF NOT EXISTS regions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sido TEXT NOT NULL,
  sigungu TEXT NOT NULL,
  dong TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(sido, sigungu, dong)
);
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  nickname TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
  id TEXT PRIMARY KEY,
  user_id TEXT DEFAULT '',
  region TEXT NOT NULL,
  pet_type TEXT NOT NULL DEFAULT 'etc',
  pet_name TEXT DEFAULT '',
  pet_breed TEXT DEFAULT '',
  pet_age TEXT DEFAULT '',
  caption TEXT DEFAULT '',
  title TEXT DEFAULT '',
  category TEXT NOT NULL DEFAULT 'feed',
  info_cat TEXT DEFAULT '',
  topic TEXT DEFAULT '',
  author TEXT DEFAULT '동네주민',
  image_path TEXT DEFAULT '',
  media_kind TEXT DEFAULT '',
  media_id TEXT DEFAULT '',
  cover_id TEXT DEFAULT '',
  base_likes INTEGER DEFAULT 0,
  created_at TEXT NOT NULL,
  month_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS likes (
  post_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (post_id, user_id)
);
CREATE TABLE IF NOT EXISTS comments (
  id TEXT PRIMARY KEY,
  post_id TEXT NOT NULL,
  user_id TEXT DEFAULT '',
  author TEXT DEFAULT '동네주민',
  text TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ads (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT DEFAULT '동물병원',
  region TEXT DEFAULT '전국',
  headline TEXT DEFAULT '',
  description TEXT DEFAULT '',
  offer TEXT DEFAULT '',
  phone TEXT DEFAULT '',
  color TEXT DEFAULT 'coral',
  price INTEGER DEFAULT 30000,
  active INTEGER DEFAULT 1,
  clicks INTEGER DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
  id TEXT PRIMARY KEY,
  mime TEXT DEFAULT 'application/octet-stream',
  size INTEGER DEFAULT 0,
  chunks INTEGER DEFAULT 1,
  kind TEXT DEFAULT 'image',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS uploads (
  id TEXT PRIMARY KEY,
  kind TEXT DEFAULT 'image',
  mime TEXT DEFAULT 'application/octet-stream',
  size INTEGER DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
  id TEXT PRIMARY KEY,
  post_id TEXT NOT NULL,
  user_id TEXT DEFAULT '',
  reason TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE(post_id, user_id)
);
CREATE TABLE IF NOT EXISTS inquiries (
  id TEXT PRIMARY KEY,
  shop_name TEXT NOT NULL,
  category TEXT DEFAULT '',
  region TEXT DEFAULT '',
  contact TEXT DEFAULT '',
  message TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_region ON posts(region, category, created_at);
CREATE INDEX IF NOT EXISTS idx_comments_post ON comments(post_id, created_at);
"""

# PostgreSQL 용 스키마 (SQLite 의 AUTOINCREMENT → SERIAL)
PG_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS meta (
      k TEXT PRIMARY KEY,
      v TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS regions (
      id SERIAL PRIMARY KEY,
      sido TEXT NOT NULL,
      sigungu TEXT NOT NULL,
      dong TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE(sido, sigungu, dong)
    )""",
    """CREATE TABLE IF NOT EXISTS users (
      id TEXT PRIMARY KEY,
      nickname TEXT DEFAULT '',
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS posts (
      id TEXT PRIMARY KEY,
      user_id TEXT DEFAULT '',
      region TEXT NOT NULL,
      pet_type TEXT NOT NULL DEFAULT 'etc',
      pet_name TEXT DEFAULT '',
      pet_breed TEXT DEFAULT '',
      pet_age TEXT DEFAULT '',
      caption TEXT DEFAULT '',
      title TEXT DEFAULT '',
      category TEXT NOT NULL DEFAULT 'feed',
      info_cat TEXT DEFAULT '',
      topic TEXT DEFAULT '',
      author TEXT DEFAULT '동네주민',
      image_path TEXT DEFAULT '',
      media_kind TEXT DEFAULT '',
      media_id TEXT DEFAULT '',
      cover_id TEXT DEFAULT '',
      base_likes INTEGER DEFAULT 0,
      created_at TEXT NOT NULL,
      month_key TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS likes (
      post_id TEXT NOT NULL,
      user_id TEXT NOT NULL,
      created_at TEXT NOT NULL,
      PRIMARY KEY (post_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS comments (
      id TEXT PRIMARY KEY,
      post_id TEXT NOT NULL,
      user_id TEXT DEFAULT '',
      author TEXT DEFAULT '동네주민',
      text TEXT NOT NULL,
      created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS ads (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      category TEXT DEFAULT '동물병원',
      region TEXT DEFAULT '전국',
      headline TEXT DEFAULT '',
      description TEXT DEFAULT '',
      offer TEXT DEFAULT '',
      phone TEXT DEFAULT '',
      color TEXT DEFAULT 'coral',
      price INTEGER DEFAULT 30000,
      active INTEGER DEFAULT 1,
      clicks INTEGER DEFAULT 0,
      created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS media (
      id TEXT PRIMARY KEY,
      mime TEXT DEFAULT 'application/octet-stream',
      size INTEGER DEFAULT 0,
      chunks INTEGER DEFAULT 1,
      kind TEXT DEFAULT 'image',
      created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS uploads (
      id TEXT PRIMARY KEY,
      kind TEXT DEFAULT 'image',
      mime TEXT DEFAULT 'application/octet-stream',
      size INTEGER DEFAULT 0,
      created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS reports (
      id TEXT PRIMARY KEY,
      post_id TEXT NOT NULL,
      user_id TEXT DEFAULT '',
      reason TEXT DEFAULT '',
      created_at TEXT NOT NULL,
      UNIQUE(post_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS inquiries (
      id TEXT PRIMARY KEY,
      shop_name TEXT NOT NULL,
      category TEXT DEFAULT '',
      region TEXT DEFAULT '',
      contact TEXT DEFAULT '',
      message TEXT DEFAULT '',
      created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_posts_region ON posts(region, category, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_comments_post ON comments(post_id, created_at)",
]
PG_ADVISORY_KEY = 20261228


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def now_kst():
    return datetime.now(KST)


def now_iso():
    return now_kst().isoformat(timespec="seconds")


def data_dir():
    d = os.environ.get("DATA_DIR") or os.path.join(BASE_DIR, "data")
    os.makedirs(d, exist_ok=True)
    os.makedirs(os.path.join(d, "media"), exist_ok=True)
    os.makedirs(os.path.join(d, "uploads"), exist_ok=True)
    return d


class PgRow(dict):
    """sqlite3.Row 처럼 `row["col"]` 과 `row[0]` 을 둘 다 지원하는 행 객체."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return dict.__getitem__(self, list(self.keys())[key])
        return dict.__getitem__(self, key)


def _pg_row_factory(cursor):
    names = [c.name for c in (cursor.description or [])]

    def make_row(values):
        return PgRow(zip(names, values))

    return make_row


class PgConnection:
    """sqlite3.Connection 과 같은 인터페이스(execute → fetchone/fetchall, ? 자리표시자,
    commit/rollback/close)로 PostgreSQL(psycopg 3)을 쓰게 해 주는 얇은 래퍼."""

    def __init__(self, url):
        import psycopg

        self._pg = psycopg
        # Supabase pooler(pgbouncer) 경유 시 준비된 문(extended protocol) 캐시를 끕니다.
        self._conn = psycopg.connect(
            url,
            connect_timeout=20,
            prepare_threshold=None,
            row_factory=_pg_row_factory,
        )

    @staticmethod
    def _adapt(sql):
        q = sql.replace("?", "%s")
        head = q.lstrip()[:40].upper()
        if head.startswith("INSERT OR IGNORE INTO"):
            q = q.replace("INSERT OR IGNORE INTO", "INSERT INTO", 1)
            if "ON CONFLICT" not in q.upper():
                q = q.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        return q

    def execute(self, sql, params=()):
        try:
            return self._conn.execute(self._adapt(sql), params or None)
        except self._pg.Error:
            try:
                self._conn.rollback()
            except Exception:
                pass
            raise

    def executescript(self, script):
        for stmt in [s.strip() for s in script.split(";") if s.strip()]:
            self._conn.execute(stmt)
        self._conn.commit()

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_db():
    if USE_POSTGRES:
        return PgConnection(DATABASE_URL)
    conn = sqlite3.connect(os.path.join(data_dir(), "pettown.db"), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# Supabase Storage (업로드된 사진·영상 영구 보관)
# ---------------------------------------------------------------------------
def storage_enabled():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)


def _storage_key(mid):
    return f"media/{mid}"


def _storage_request(method, path, data=None, headers=None, timeout=90):
    url = f"{SUPABASE_URL}/storage/v1/{path}"
    h = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": "Bearer " + SUPABASE_SERVICE_ROLE_KEY,
    }
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


def storage_upload(mid, data, mime):
    """Supabase Storage 버킷에 파일을 올립니다. 실패 시 최대 2번 재시도."""
    path = f"object/{quote(SUPABASE_BUCKET)}/{quote(_storage_key(mid), safe='/')}"
    last_err = None
    for attempt in range(3):
        try:
            _storage_request(
                "POST",
                path,
                data=data,
                headers={
                    "Content-Type": mime or "application/octet-stream",
                    "x-upsert": "true",
                },
            )
            return True
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(0.6 * (attempt + 1))
    print(f"[pet-town] storage upload failed for {mid}: {last_err}")
    return False


def storage_download(mid):
    """Storage 에서 파일 전체를 내려받습니다. 없으면 None."""
    path = f"object/{quote(SUPABASE_BUCKET)}/{quote(_storage_key(mid), safe='/')}"
    try:
        _, data = _storage_request("GET", path)
        return data
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            return None
        print(f"[pet-town] storage download HTTP {e.code} for {mid}")
        return None
    except Exception as e:  # noqa: BLE001
        print(f"[pet-town] storage download failed for {mid}: {e}")
        return None


def storage_delete(mid):
    path = f"object/{quote(SUPABASE_BUCKET)}/{quote(_storage_key(mid), safe='/')}"
    try:
        _storage_request("DELETE", path)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[pet-town] storage delete failed for {mid}: {e}")
        return False


def ensure_local_media(mid):
    """로컬(data/media/<mid>)에 파일이 없으면 Supabase Storage 에서 받아 캐시합니다."""
    path = os.path.join(data_dir(), "media", mid)
    if os.path.isfile(path):
        return path
    if not storage_enabled():
        return None
    data = storage_download(mid)
    if data is None:
        return None
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------
# 이용자 / 관리자 식별
# ---------------------------------------------------------------------------
USER_ID_RE = re.compile(r"[^A-Za-z0-9_-]")


def current_user():
    """기기별 익명 ID. 헤더가 없으면 서버가 고정한 guest 로 동작합니다."""
    uid = request.headers.get("X-User") or ""
    auth = request.headers.get("Authorization") or ""
    if not uid and auth.lower().startswith("bearer "):
        uid = auth[7:]
    uid = USER_ID_RE.sub("", str(uid).strip())[:64]
    return uid or "guest"


def header_nickname():
    # 브라우저 fetch 헤더에는 한글을 그대로 넣을 수 없어(ISO-8859-1 제한) 앱은
    # X-Nickname 을 encodeURIComponent 로 보냅니다. 퍼센트 인코딩을 풀어 읽습니다.
    raw = str(request.headers.get("X-Nickname") or "")
    if "%" in raw:
        try:
            raw = unquote(raw)
        except Exception:
            pass
    return " ".join(raw.split())[:20]


def stored_nickname(conn, uid):
    row = conn.execute("SELECT nickname FROM users WHERE id=?", (uid,)).fetchone()
    return (row["nickname"] if row and row["nickname"] else "")


def display_nickname(conn, uid, fallback="동네주민"):
    return stored_nickname(conn, uid) or header_nickname() or fallback


def touch_user(conn, uid, nickname=""):
    """처음 보는 기기면 users 행을 만들고, 닉네임이 있으면 갱신합니다."""
    now = now_iso()
    row = conn.execute("SELECT id, nickname FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        conn.execute(
            "INSERT INTO users(id, nickname, created_at, updated_at) VALUES(?,?,?,?)",
            (uid, nickname, now, now),
        )
    elif nickname and nickname != row["nickname"]:
        conn.execute("UPDATE users SET nickname=?, updated_at=? WHERE id=?", (nickname, now, uid))


def is_admin():
    """ADMIN_TOKEN 이 설정된 경우에만 관리자 API 를 엽니다(기본은 모두 잠김)."""
    if not ADMIN_TOKEN:
        return False
    token = request.headers.get("X-Admin-Token") or ""
    return bool(token) and hmac.compare_digest(str(token), ADMIN_TOKEN)


def require_admin():
    if is_admin():
        return None
    if not ADMIN_TOKEN:
        return jsonify(error="서버에 ADMIN_TOKEN 이 설정되지 않아 관리자 기능이 꺼져 있어요"), 403
    return jsonify(error="관리자 암호가 맞지 않아요"), 401


# ---------------------------------------------------------------------------
# CORS — Capacitor(WebView) 와 다른 도메인 웹에서도 API 호출 허용
# ---------------------------------------------------------------------------
def add_cors(resp):
    origin = request.headers.get("Origin") or ""
    if not CORS_ORIGINS or "*" in CORS_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = "*"
    elif origin and origin in CORS_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, X-User, X-Nickname, X-Admin-Token, Authorization"
    )
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


@app.before_request
def cors_preflight():
    if request.method == "OPTIONS":
        return add_cors(app.make_response(("", 204)))
    return None


@app.after_request
def cors_after(resp):
    return add_cors(resp)


def region_parts(full):
    parts = [p for p in str(full or "").strip().split() if p]
    if len(parts) < 3:
        return None
    return parts[0], parts[1], " ".join(parts[2:])


def normalize_region(conn, full):
    full = " ".join(str(full or "").split())
    if not full:
        return None
    if conn.execute("SELECT 1 FROM regions WHERE sido || ' ' || sigungu || ' ' || dong = ?", (full,)).fetchone():
        return full
    parts = region_parts(full)
    if not parts:
        return None
    sido, sigungu, dong = parts
    if len(sido) > 20 or len(sigungu) > 20 or len(dong) > 20:
        return None
    try:
        conn.execute(
            "INSERT OR IGNORE INTO regions(sido, sigungu, dong, created_at) VALUES(?,?,?,?)",
            (sido, sigungu, dong, now_iso()),
        )
        conn.commit()
    except Exception:  # sqlite3.Error / psycopg.Error
        try:
            conn.rollback()
        except Exception:
            pass
        return None
    return f"{sido} {sigungu} {dong}"


def regions_list(conn):
    rows = conn.execute("SELECT sido, sigungu, dong FROM regions ORDER BY id ASC").fetchall()
    out = []
    for r in rows:
        out.append({
            "sido": r["sido"],
            "sigungu": r["sigungu"],
            "dong": r["dong"],
            "full": f"{r['sido']} {r['sigungu']} {r['dong']}",
        })
    return out


def media_dict(row):
    if not row:
        return None
    return {
        "id": row["id"],
        "mime": row["mime"],
        "size": row["size"],
        "chunks": row["chunks"],
        "kind": row["kind"],
    }


def post_json(p, media_map, likes_map, comments_map):
    return {
        "id": p["id"],
        "region": p["region"],
        "pet_type": p["pet_type"],
        "pet_name": p["pet_name"],
        "pet_breed": p["pet_breed"],
        "pet_age": p["pet_age"],
        "caption": p["caption"],
        "title": p["title"],
        "category": p["category"],
        "info_cat": p["info_cat"],
        "topic": p["topic"],
        "author": p["author"],
        "image_path": p["image_path"],
        "media_kind": p["media_kind"],
        "media": media_map.get(p["media_id"]) if p["media_id"] else None,
        "cover": media_map.get(p["cover_id"]) if p["cover_id"] else None,
        "likes": (p["base_likes"] or 0) + likes_map.get(p["id"], 0),
        "comment_count": len(comments_map.get(p["id"], [])),
        "comments": comments_map.get(p["id"], []),
        "created_at": p["created_at"],
        "month_key": p["month_key"],
    }


def load_maps(conn):
    media_map = {r["id"]: media_dict(r) for r in conn.execute("SELECT * FROM media")}
    likes_map = {r["post_id"]: r["c"] for r in conn.execute("SELECT post_id, COUNT(*) AS c FROM likes GROUP BY post_id")}
    comments_map = {}
    for c in conn.execute("SELECT * FROM comments ORDER BY created_at ASC, id ASC"):
        comments_map.setdefault(c["post_id"], []).append({
            "id": c["id"],
            "author": c["author"],
            "text": c["text"],
            "created_at": c["created_at"],
        })
    return media_map, likes_map, comments_map


def ad_json(r):
    return {
        "id": r["id"],
        "name": r["name"],
        "category": r["category"],
        "region": r["region"],
        "headline": r["headline"],
        "description": r["description"],
        "offer": r["offer"],
        "phone": r["phone"],
        "color": r["color"],
        "price": r["price"],
        "active": bool(r["active"]),
        "clicks": r["clicks"],
        "created_at": r["created_at"],
    }


# ---------------------------------------------------------------------------
# seed data
# ---------------------------------------------------------------------------
def _ago(hours=0.0, days=0):
    now = now_kst()
    t = now - timedelta(days=days, hours=hours)
    if t.strftime("%Y-%m") != now.strftime("%Y-%m"):
        t = now - timedelta(minutes=max(5, int(hours + days * 24)))
    return t


def _iso(dt):
    return dt.isoformat(timespec="seconds")


SEED_REGIONS = [
    ("경기도", "시흥시", "능곡동"),
    ("경기도", "시흥시", "장곡동"),
    ("경기도", "시흥시", "목감동"),
    ("경기도", "시흥시", "배곧동"),
    ("경기도", "시흥시", "정왕동"),
    ("서울특별시", "성동구", "성수동"),
    ("서울특별시", "마포구", "연남동"),
    ("서울특별시", "용산구", "한남동"),
    ("인천광역시", "연수구", "송도동"),
    ("부산광역시", "해운대구", "우동"),
    ("경기도", "수원시", "영통동"),
    ("경기도", "고양시", "일산동"),
]

# feed posts: (id, region, pet_type, name, breed, age, caption, image_path, base_likes, author, hours_ago, days_ago, comments[(author, text, minutes_after)])
SEED_FEED = [
    ("seed-mungi", "경기도 시흥시 능곡동", "cat", "뭉이", "스코티시폴드", "",
     "빨간 캔을 신기한 듯 한참 들여다보는 뭉이 🥤 접힌 귀가 매력 포인트! 시흥시 능곡동 뭉이의 오늘 🐱",
     "img/mungi.jpg", 0, "뭉이네", 1, 0, []),
    ("seed-01", "경기도 시흥시 능곡동", "dog", "초코", "말티즈", "3살",
     "능곡천변 산책길에 벚꽃이 활짝 폈어요🌸 초코가 꽃보다 예뻐서 한 컷! 오늘 오후 3시쯤 같이 산책해요~",
     "img/pet1.jpg", 87, "초코맘", 2, 0,
     [("능곡동 이웃", "우와 초코 너무 귀여워요! 벚꽃이랑 찰떡이네요🌸", 12),
      ("장곡동 댕댕맘", "산책길 어디쯤인가요? 저도 내일 데려가보려고요!", 35)]),
    ("seed-02", "경기도 시흥시 능곡동", "cat", "보리", "코리안숏헤어", "5살",
     "햇살 좋은 오후 창가 자리 보리는 오늘도 꿀잠 😴 이 집 주인은 저예요.",
     "img/pet2.jpg", 64, "보리집사", 5, 0,
     [("장곡동 고양이집사", "보리 표정 완전 힐링이에요 ㅎㅎ", 22)]),
    ("seed-03", "경기도 시흥시 능곡동", "dog", "몽이", "웰시코기", "2살",
     "능곡 공원 잔디에서 몽이를 만났어요! 공놀이에 진심입니다 🎾",
     "img/pet3.jpg", 52, "몽이형", 24, 0,
     [("배곧동 댕댕맘", "코기 웃는 거 너무 귀엽네요! 잔디밭 위치 알려주세요~", 60)]),
    ("seed-04", "경기도 시흥시 능곡동", "cat", "루나", "브리티시숏헤어", "4살",
     "소파는 원래 제 거예요. 루나의 눈빛 안내 좀 부탁드립니다… 👀",
     "img/pet4.jpg", 45, "루나언니", 26, 1, []),
    ("seed-05", "경기도 시흥시 능곡동", "small", "콩이", "드워프토끼", "1살",
     "콩이는 당근 앞에서만 착해져요 🥕 오늘도 당근 한 개 순삭!",
     "img/pet5.jpg", 38, "콩이네", 50, 2,
     [("능곡 토끼맘", "콩이 식빵 같은 엉덩이 너무 귀요미🥕", 45)]),
    ("seed-06", "경기도 시흥시 능곡동", "exotic", "구름", "잉꼬", "2살",
     "구름이가 새 벽지 갈아줘서 기분 좋은 아침 🎶 안녕! 안녕!",
     "img/pet6.jpg", 33, "구름아빠", 51, 2, []),
    ("seed-07", "경기도 시흥시 능곡동", "dog", "별이", "포메라니안", "4살",
     "낙엽 밟는 소리를 제일 좋아하는 별이🍂 능곡 근처 가을 산책 코스 추천해주세요",
     "img/pet7.jpg", 29, "별이누나", 72, 3,
     [("목감동 이웃", "별이 넘 복슬복슬해요! 저는 목감천변 추천해요🍂", 80)]),
    ("seed-08", "경기도 시흥시 능곡동", "dog", "두부", "비숑프리제", "2살",
     "아침 7시 능곡천변 러닝 같이 뛰는 두부 🏃 오늘도 3km 완주!",
     "img/pet8.jpg", 24, "두부아빠", 74, 3, []),
    ("seed-09", "경기도 시흥시 능곡동", "dog", "해피", "골든리트리버", "1살",
     "공만 보면 눈이 반짝반짝 ✨ 해피의 인생 테니스공",
     "img/pet9.jpg", 21, "해피가족", 96, 4, []),
    ("seed-10", "경기도 시흥시 능곡동", "cat", "나비", "코리안숏헤어", "6살",
     "나비가 바구니 안에 쏙 들어가서 낮잠 자요 🧺 포근한 하루 보내세요",
     "img/pet10.jpg", 17, "나비할머니", 99, 4, []),
    ("seed-11", "경기도 시흥시 배곧동", "dog", "호두", "시바견", "3살",
     "배곧동 펫카페에 놀러 왔어요 ☕ 호두가 라떼 향을 너무 좋아해요 ㅎㅎ",
     "img/pet11.jpg", 31, "호두맘", 5, 0, []),
    ("seed-12", "서울특별시 성동구 성수동", "dog", "밤이", "푸들", "4살",
     "성수동 연무장길 산책은 사람도 댕댕이도 힐링 코스 🐾",
     "img/pet7.jpg", 58, "밤이형", 6, 0, []),
    ("seed-13", "서울특별시 성동구 성수동", "cat", "치즈", "러시안블루", "2살",
     "성수동 카페 창가에 앉은 치즈. 오늘의 모델은 저입니다.",
     "img/pet4.jpg", 44, "치즈집사", 30, 1, []),
    ("seed-14", "서울특별시 마포구 연남동", "cat", "솜이", "아메리칸숏헤어", "1살",
     "연남 꽃집 앞 박스에 폭 파묻힌 솜이 🧺",
     "img/pet12.jpg", 49, "솜이누나", 7, 0, []),
    ("seed-15", "서울특별시 용산구 한남동", "cat", "모카", "코리안숏헤어", "3살",
     "한남동 집 베란다에서 오후 햇살 맞는 모카 ☀️",
     "img/pet10.jpg", 36, "모카집사", 9, 0, []),
]

# info posts: (id, info_cat, topic, title, body, author, base_likes, hours_ago, days_ago, comments)
SEED_INFO = [
    ("info-01", "강아지", "산책", "능곡천변 강아지 산책 코스 추천해요 (2.4km)",
     "물가 쪽은 계단 없이 평지라 노령견도 편해요. 중간에 배변봉투함 두 곳, 그늘이 많아 한여름엔 저녁 7시 이후가 좋아요. 능곡초 뒤편 주차장에서 출발하면 왕복 40분 정도 걸립니다.",
     "능곡동 견주", 18, 6, 0,
     [("두부아빠", "저도 매일 그 코스 뛰어요! 아침엔 한적해서 좋아요👍", 30)]),
    ("info-02", "강아지", "사료·간식", "피부 예민한 아이에게 좋았던 연어 사료 후기",
     "초코가 피부가 예민해서 두 달째 저알러지 연어 사료를 먹고 있어요. 눈물자국이 확 줄고 알갱이도 작아서 먹기 편해 보여요. 동네 매장보다 정기배송이 3천 원쯤 저렴했습니다.",
     "초코맘", 15, 28, 1, []),
    ("info-03", "고양이", "동물병원", "능곡동 스마일 동물병원 다녀온 후기",
     "토요일 오전에 방문했는데 대기 15분 정도였어요. 예방접종과 심장사상충 상담까지 받고 6만 원 나왔습니다. 원장님이 꼼꼼하게 설명해 주셔서 좋았어요.",
     "보리집사", 22, 52, 2,
     [("루나언니", "저도 다음 주에 중성화 상담 가려고요! 정보 감사해요", 50)]),
    ("info-04", "강아지", "훈련", "한 달 만에 산책 줄 당김 고친 방법",
     "산책 전 5분만 '눈 마주치면 칭찬+간식'을 반복했어요. 10분씩 한 번보다 짧게 자주 하는 게 훨씬 효과 좋았습니다. 지금은 옆에 나란히 잘 걷습니다!",
     "몽이형", 12, 75, 3, []),
    ("info-05", "고양이", "사료·간식", "고양이 습식 캔 갈아탈 때 꿀팁",
     "기존 사료에 캔을 조금씩 섞어 비율을 늘려갔어요. 한 번에 바꾸면 소화가 안 맞을 수 있어서 2주에 걸쳐 천천히 바꾸는 걸 추천해요.",
     "나비할머니", 9, 100, 4, []),
    ("info-06", "기타", "기타", "소동물 키우기 전에 꼭 알아둘 점",
     "토끼·햄스터는 초기 병원비가 생각보다 많이 들어요. 집 근처 소동물 진료가 가능한 병원을 미리 확인해 두면 좋습니다. 케이지 크기와 온도 관리도 꼭 챙겨주세요!",
     "콩이네", 8, 102, 4, []),
]

SEED_ADS = [
    ("ad-01", "스마일 동물병원", "동물병원", "경기도 시흥시 능곡동",
     "능곡동 주민 첫 방문 건강검진 20% 할인", "예방접종·심장사상충·피부 상담까지 한 번에. 네이버 예약 가능",
     "첫 건강검진 20%", "031-000-0001", "coral", 50000),
    ("ad-02", "포근 애견미용실", "애견미용실", "경기도 시흥시 능곡동",
     "목욕 + 부분미용 콤보 15% 할인", "말티즈·비숑·포메 전문, 1:1 단독 케어로 스트레스 없이",
     "목욕+부분미용 15%", "031-000-0002", "pink", 40000),
    ("ad-03", "멍냥 펫카페 배곧점", "펫카페", "경기도 시흥시 배곧동",
     "반려견 동반 시 수제간식 무료", "배곧 바다뷰 대형견 놀이터 완비. 주말 야외 테라스 인기",
     "수제간식 서비스", "031-000-0003", "mint", 35000),
    ("ad-04", "24시 시흥 펫메디컬", "동물병원", "경기도 시흥시",
     "야간 응급진료 상시 대기", "시흥시 전 지역 심야 응급·수술 가능. 예약 시 대기 최소화",
     "야간 응대 24시", "031-000-0004", "blue", 80000),
    ("ad-05", "성수 댕댕살롱", "애견미용실", "서울특별시 성동구 성수동",
     "성수동 반려인 신규 방문 20% 할인", "프리미엄 천연샴푸·아로마 스파, 소형견 전문",
     "신규 20%", "02-000-0005", "coral", 60000),
    ("ad-06", "연남 고양이 책방", "펫카페", "서울특별시 마포구 연남동",
     "고양이 사진집과 함께하는 조용한 반려인 북카페", "반려묘 사진집·수제 쿠키·음료. 반려동물 동반 테라스",
     "음료 1+1", "02-000-0006", "pink", 45000),
]


def seed(conn):
    now = now_kst()
    created = now_iso()
    for sido, sigungu, dong in SEED_REGIONS:
        conn.execute(
            "INSERT OR IGNORE INTO regions(sido, sigungu, dong, created_at) VALUES(?,?,?,?)",
            (sido, sigungu, dong, created),
        )

    for (pid, region, ptype, name, breed, age, caption, img, base_likes, author,
         hours, days, comments) in SEED_FEED:
        t = _ago(hours=hours, days=days)
        ts = _iso(t)
        conn.execute(
            """INSERT OR IGNORE INTO posts(id, region, pet_type, pet_name, pet_breed, pet_age, caption, title,
               category, info_cat, topic, author, image_path, media_kind, base_likes, created_at, month_key)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, region, ptype, name, breed, age, caption, "", "feed", "", "", author,
             img, "", base_likes, ts, ts[:7]),
        )
        for n, (c_author, c_text, mins) in enumerate(comments):
            ct = _iso(t + timedelta(minutes=mins))
            conn.execute(
                "INSERT OR IGNORE INTO comments(id, post_id, user_id, author, text, created_at) VALUES(?,?,?,?,?,?)",
                (f"c-{pid}-{n+1}", pid, "", c_author, c_text, ct),
            )

    for (iid, info_cat, topic, title, body, author, base_likes, hours, days, comments) in SEED_INFO:
        t = _ago(hours=hours, days=days)
        ts = _iso(t)
        conn.execute(
            """INSERT OR IGNORE INTO posts(id, region, pet_type, pet_name, pet_breed, pet_age, caption, title,
               category, info_cat, topic, author, image_path, media_kind, base_likes, created_at, month_key)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (iid, "경기도 시흥시 능곡동", "etc", "", "", "", body, title,
             "info", info_cat, topic, author, "", "", base_likes, ts, ts[:7]),
        )
        for n, (c_author, c_text, mins) in enumerate(comments):
            ct = _iso(t + timedelta(minutes=mins))
            conn.execute(
                "INSERT OR IGNORE INTO comments(id, post_id, user_id, author, text, created_at) VALUES(?,?,?,?,?,?)",
                (f"c-{iid}-{n+1}", iid, "", c_author, c_text, ct),
            )

    for n, (aid, name, cat, region, headline, desc, offer, phone, color, price) in enumerate(SEED_ADS):
        conn.execute(
            """INSERT OR IGNORE INTO ads(id, name, category, region, headline, description, offer, phone, color,
               price, active, clicks, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (aid, name, cat, region, headline, desc, offer, phone, color, price, 1, 0,
             _iso(now - timedelta(minutes=60 - n))),
        )


_DB_READY = False
_INIT_LOCK = threading.Lock()


def _init_sqlite():
    # gunicorn 워커가 여러 개라 첫 요청이 동시에 들어오면 시드가 두 번 실행될 수 있어
    # BEGIN IMMEDIATE 로 잠그고 seeded 표시를 안에서 다시 확인합니다.
    for attempt in range(3):
        conn = get_db()
        try:
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT v FROM meta WHERE k='seeded'").fetchone()
            if not row:
                if SEED_DEMO:
                    seed(conn)
                else:
                    # 예시 게시물 없이 동네 목록만 준비
                    created = now_iso()
                    for sido, sigungu, dong in SEED_REGIONS:
                        conn.execute(
                            "INSERT OR IGNORE INTO regions(sido, sigungu, dong, created_at) VALUES(?,?,?,?)",
                            (sido, sigungu, dong, created),
                        )
                conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('seeded', '1')")
            conn.commit()
            return
        except sqlite3.OperationalError:
            conn.rollback()
            if attempt == 2:
                raise
            time.sleep(0.4)
        finally:
            conn.close()


def _init_pg():
    # 여러 워커가 동시에 첫 요청을 받아도 스키마·시드가 한 번만 돌도록
    # 트랜잭션 잠금(pg_advisory_xact_lock) 안에서 확인합니다.
    conn = get_db()
    try:
        conn.execute("SELECT pg_advisory_xact_lock(%d)" % PG_ADVISORY_KEY)
        for stmt in PG_SCHEMA:
            conn.execute(stmt)
        row = conn.execute("SELECT v FROM meta WHERE k='seeded'").fetchone()
        if not row:
            if SEED_DEMO:
                seed(conn)
            else:
                created = now_iso()
                for sido, sigungu, dong in SEED_REGIONS:
                    conn.execute(
                        "INSERT OR IGNORE INTO regions(sido, sigungu, dong, created_at) VALUES(?,?,?,?)",
                        (sido, sigungu, dong, created),
                    )
            conn.execute("INSERT INTO meta(k, v) VALUES('seeded', '1') ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v")
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def init_db():
    global _DB_READY
    if _DB_READY:
        return
    with _INIT_LOCK:
        if _DB_READY:
            return
        if USE_POSTGRES:
            _init_pg()
        else:
            _init_sqlite()
        _DB_READY = True


def post_response(conn, post_id):
    media_map, likes_map, comments_map = load_maps(conn)
    row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if not row:
        return None
    return post_json(row, media_map, likes_map, comments_map)


# ---------------------------------------------------------------------------
# routes: load / mine
# ---------------------------------------------------------------------------
@app.get("/api/load")
def api_load():
    init_db()
    user = current_user()
    conn = get_db()
    try:
        touch_user(conn, user, header_nickname())
        conn.commit()
        media_map, likes_map, comments_map = load_maps(conn)
        posts = [post_json(r, media_map, likes_map, comments_map)
                 for r in conn.execute("SELECT * FROM posts ORDER BY created_at DESC, id ASC")]
        own_ids = set()
        if user != "guest":
            own_ids = {r["id"] for r in conn.execute("SELECT id FROM posts WHERE user_id=?", (user,))}
        for p in posts:
            p["can_delete"] = p["id"] in own_ids
        ads = [ad_json(r) for r in conn.execute("SELECT * FROM ads ORDER BY created_at ASC, id ASC")]
        return jsonify(
            month=now_kst().strftime("%Y-%m"),
            default_region=DEFAULT_REGION,
            regions=regions_list(conn),
            posts=posts,
            ads=ads,
            pet_types=PET_TYPES,
            info_cats=INFO_CATS,
            info_topics=INFO_TOPICS,
            me={"user_id": user, "nickname": display_nickname(conn, user, "")},
            admin_enabled=bool(ADMIN_TOKEN),
        )
    finally:
        conn.close()


@app.get("/api/health")
def api_health():
    init_db()
    conn = get_db()
    try:
        posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        return jsonify(
            ok=True,
            posts=posts,
            db="postgres" if USE_POSTGRES else "sqlite",
            storage="supabase" if storage_enabled() else "local",
            time=now_iso(),
            version="1.2.0",
        )
    finally:
        conn.close()


@app.get("/api/profile")
def api_profile_get():
    init_db()
    user = current_user()
    conn = get_db()
    try:
        touch_user(conn, user, header_nickname())
        conn.commit()
        nickname = display_nickname(conn, user, "")
        mine_posts = conn.execute("SELECT COUNT(*) FROM posts WHERE user_id=?", (user,)).fetchone()[0]
        mine_comments = conn.execute("SELECT COUNT(*) FROM comments WHERE user_id=?", (user,)).fetchone()[0]
        return jsonify(user_id=user, nickname=nickname, posts=mine_posts, comments=mine_comments)
    finally:
        conn.close()


@app.post("/api/profile")
def api_profile_set():
    init_db()
    user = current_user()
    data = request.get_json(silent=True) or {}
    nickname = " ".join(str(data.get("nickname") or "").split())[:20]
    conn = get_db()
    try:
        touch_user(conn, user, "")
        if nickname:
            conn.execute("UPDATE users SET nickname=?, updated_at=? WHERE id=?", (nickname, now_iso(), user))
        else:
            conn.execute("UPDATE users SET nickname='', updated_at=? WHERE id=?", (now_iso(), user))
        conn.commit()
        return jsonify(user_id=user, nickname=nickname)
    finally:
        conn.close()


@app.get("/api/mine")
def api_mine():
    init_db()
    user = request.headers.get("X-User") or "local"
    conn = get_db()
    try:
        liked = [r["post_id"] for r in conn.execute("SELECT post_id FROM likes WHERE user_id=?", (user,))]
        my_comments = [r["id"] for r in conn.execute("SELECT id FROM comments WHERE user_id=?", (user,))]
        return jsonify(liked=liked, my_comments=my_comments)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# routes: likes / comments
# ---------------------------------------------------------------------------
@app.post("/api/posts/<post_id>/like")
def api_like(post_id):
    init_db()
    user = current_user()
    conn = get_db()
    try:
        post = conn.execute("SELECT id, base_likes FROM posts WHERE id=?", (post_id,)).fetchone()
        if not post:
            return jsonify(error="게시물을 찾을 수 없어요"), 404
        exists = conn.execute(
            "SELECT 1 FROM likes WHERE post_id=? AND user_id=?", (post_id, user)
        ).fetchone()
        if exists:
            conn.execute("DELETE FROM likes WHERE post_id=? AND user_id=?", (post_id, user))
            liked = False
        else:
            conn.execute(
                "INSERT INTO likes(post_id, user_id, created_at) VALUES(?,?,?)",
                (post_id, user, now_iso()),
            )
            liked = True
        conn.commit()
        cnt = conn.execute("SELECT COUNT(*) FROM likes WHERE post_id=?", (post_id,)).fetchone()[0]
        return jsonify(post_id=post_id, liked=liked, likes=post["base_likes"] + cnt)
    finally:
        conn.close()


@app.get("/api/posts/<post_id>/comments")
def api_get_comments(post_id):
    init_db()
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, author, text, created_at FROM comments WHERE post_id=? ORDER BY created_at ASC, id ASC",
            (post_id,),
        ).fetchall()
        return jsonify(comments=[dict(r) for r in rows], comment_count=len(rows))
    finally:
        conn.close()


@app.post("/api/posts/<post_id>/comments")
def api_add_comment(post_id):
    init_db()
    user = current_user()
    data = request.get_json(silent=True) or {}
    text = " ".join(str(data.get("text") or "").split())[:300]
    if not text:
        return jsonify(error="댓글 내용을 입력해주세요"), 400
    conn = get_db()
    try:
        author = str(data.get("author") or "").strip()[:20] or display_nickname(conn, user, "동네주민")
        post = conn.execute("SELECT id FROM posts WHERE id=?", (post_id,)).fetchone()
        if not post:
            return jsonify(error="게시물을 찾을 수 없어요"), 404
        cid = "c-" + uuid.uuid4().hex[:10]
        created = now_iso()
        conn.execute(
            "INSERT INTO comments(id, post_id, user_id, author, text, created_at) VALUES(?,?,?,?,?,?)",
            (cid, post_id, user, author, text, created),
        )
        conn.commit()
        cnt = conn.execute("SELECT COUNT(*) FROM comments WHERE post_id=?", (post_id,)).fetchone()[0]
        return jsonify(
            comment={"id": cid, "author": author, "text": text, "created_at": created, "mine": True},
            comment_count=cnt,
        ), 201
    finally:
        conn.close()


@app.delete("/api/comments/<cid>")
def api_delete_comment(cid):
    init_db()
    user = current_user()
    conn = get_db()
    try:
        row = conn.execute("SELECT post_id, user_id FROM comments WHERE id=?", (cid,)).fetchone()
        if not row:
            return jsonify(error="댓글을 찾을 수 없어요"), 404
        if not is_admin() and (not row["user_id"] or row["user_id"] != user):
            return jsonify(error="내가 쓴 댓글만 삭제할 수 있어요"), 403
        conn.execute("DELETE FROM comments WHERE id=?", (cid,))
        conn.commit()
        cnt = conn.execute("SELECT COUNT(*) FROM comments WHERE post_id=?", (row["post_id"],)).fetchone()[0]
        return jsonify(ok=True, post_id=row["post_id"], comment_count=cnt)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# routes: posts create
# ---------------------------------------------------------------------------
@app.post("/api/posts")
def api_create_post():
    init_db()
    user = current_user()
    data = request.get_json(silent=True) or {}
    category = "info" if str(data.get("category") or "") == "info" else "feed"
    conn = get_db()
    try:
        region = normalize_region(conn, data.get("region"))
        if not region:
            return jsonify(error="동네(시/도·시/군/구·동)를 확인해주세요"), 400

        caption = str(data.get("caption") or "").strip()[:1500]
        title = str(data.get("title") or "").strip()[:100]
        author = str(data.get("author") or "").strip()[:20]
        nickname = display_nickname(conn, user, "")
        media_id = str(data.get("media_id") or "").strip()
        cover_id = str(data.get("cover_id") or "").strip()
        media_kind = str(data.get("media_kind") or "").strip()
        pet_type = str(data.get("pet_type") or "etc").strip()
        pet_name = str(data.get("pet_name") or "").strip()[:20]
        pet_breed = str(data.get("pet_breed") or "").strip()[:30]
        pet_age = str(data.get("pet_age") or "").strip()[:10]

        if category == "feed":
            if pet_type not in PET_TYPES:
                pet_type = "etc"
            if not pet_name:
                return jsonify(error="반려동물 이름을 입력해주세요"), 400
            if not caption and not media_id:
                return jsonify(error="한 줄 자랑이나 사진·영상을 올려주세요"), 400
            if not author:
                author = nickname or f"{pet_name} 보호자"
            info_cat, topic = "", ""
        else:
            if not title:
                return jsonify(error="제목을 입력해주세요"), 400
            if not caption:
                return jsonify(error="내용을 입력해주세요"), 400
            info_cat = str(data.get("info_cat") or "기타")
            if info_cat not in INFO_CATS:
                info_cat = "기타"
            topic = str(data.get("topic") or "기타")
            if topic not in INFO_TOPICS:
                topic = "기타"
            if not author:
                author = nickname or "동네주민"
            pet_name, pet_breed, pet_age, pet_type = "", "", "", "etc"

        if media_id:
            m = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
            if not m:
                return jsonify(error="업로드된 미디어를 찾을 수 없어요"), 400
            if media_kind not in ("image", "video"):
                media_kind = "image" if m["kind"] == "image" else "video"
        else:
            media_kind = ""

        if cover_id:
            c = conn.execute("SELECT * FROM media WHERE id=?", (cover_id,)).fetchone()
            if not c:
                cover_id = ""

        pid = "p-" + uuid.uuid4().hex[:10]
        created = now_iso()
        conn.execute(
            """INSERT INTO posts(id, user_id, region, pet_type, pet_name, pet_breed, pet_age, caption, title,
               category, info_cat, topic, author, image_path, media_kind, media_id, cover_id,
               base_likes, created_at, month_key)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, user, region, pet_type, pet_name, pet_breed, pet_age, caption, title,
             category, info_cat, topic, author, "", media_kind, media_id, cover_id,
             0, created, created[:7]),
        )
        conn.commit()
        return jsonify(post=post_response(conn, pid)), 201
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# routes: 신고 / 글 삭제 (이용자 안전)
# ---------------------------------------------------------------------------
@app.post("/api/posts/<post_id>/report")
def api_report_post(post_id):
    init_db()
    user = current_user()
    data = request.get_json(silent=True) or {}
    reason = " ".join(str(data.get("reason") or "").split())[:200] or "신고"
    conn = get_db()
    try:
        post = conn.execute("SELECT id FROM posts WHERE id=?", (post_id,)).fetchone()
        if not post:
            return jsonify(error="게시물을 찾을 수 없어요"), 404
        exists = conn.execute(
            "SELECT 1 FROM reports WHERE post_id=? AND user_id=?", (post_id, user)
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO reports(id, post_id, user_id, reason, created_at) VALUES(?,?,?,?,?)",
                ("r-" + uuid.uuid4().hex[:10], post_id, user, reason, now_iso()),
            )
            conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM reports WHERE post_id=?", (post_id,)).fetchone()[0]
        return jsonify(ok=True, post_id=post_id, reports=total), 201
    finally:
        conn.close()


@app.delete("/api/posts/<post_id>")
def api_delete_post(post_id):
    init_db()
    user = current_user()
    conn = get_db()
    try:
        post = conn.execute("SELECT id, user_id, media_id, cover_id FROM posts WHERE id=?", (post_id,)).fetchone()
        if not post:
            return jsonify(error="게시물을 찾을 수 없어요"), 404
        if not is_admin() and (not post["user_id"] or post["user_id"] != user):
            return jsonify(error="내가 쓴 글만 삭제할 수 있어요"), 403
        conn.execute("DELETE FROM posts WHERE id=?", (post_id,))
        conn.execute("DELETE FROM likes WHERE post_id=?", (post_id,))
        conn.execute("DELETE FROM comments WHERE post_id=?", (post_id,))
        conn.execute("DELETE FROM reports WHERE post_id=?", (post_id,))
        for mid in (post["media_id"], post["cover_id"]):
            if not mid:
                continue
            conn.execute("DELETE FROM media WHERE id=?", (mid,))
            try:
                os.remove(os.path.join(data_dir(), "media", mid))
            except OSError:
                pass
        conn.commit()
        for mid in (post["media_id"], post["cover_id"]):
            if mid and storage_enabled():
                storage_delete(mid)
        return jsonify(ok=True, id=post_id)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# routes: regions
# ---------------------------------------------------------------------------
@app.post("/api/regions")
def api_add_region():
    init_db()
    data = request.get_json(silent=True) or {}
    sido = " ".join(str(data.get("sido") or "").split())[:20]
    sigungu = " ".join(str(data.get("sigungu") or "").split())[:20]
    dong = " ".join(str(data.get("dong") or "").split())[:20]
    if not sido or not sigungu or not dong:
        return jsonify(error="시/도, 시/군/구, 동을 모두 입력해주세요"), 400
    conn = get_db()
    try:
        full = f"{sido} {sigungu} {dong}"
        exists = conn.execute(
            "SELECT 1 FROM regions WHERE sido=? AND sigungu=? AND dong=?", (sido, sigungu, dong)
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO regions(sido, sigungu, dong, created_at) VALUES(?,?,?,?)",
                (sido, sigungu, dong, now_iso()),
            )
            conn.commit()
        return jsonify(
            region={"sido": sido, "sigungu": sigungu, "dong": dong, "full": full},
            regions=regions_list(conn),
            created=not bool(exists),
        ), 201
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# routes: uploads / media
# ---------------------------------------------------------------------------
@app.post("/api/uploads/start")
def api_upload_start():
    init_db()
    data = request.get_json(silent=True) or {}
    kind = str(data.get("kind") or "image")
    if kind not in MAX_SIZES:
        kind = "image"
    mime = str(data.get("mime") or "application/octet-stream")[:80]
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size <= 0:
        return jsonify(error="빈 파일은 올릴 수 없어요"), 400
    if size > MAX_SIZES[kind]:
        return jsonify(error="파일 용량이 너무 커요"), 400
    uid = "u-" + uuid.uuid4().hex[:12]
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO uploads(id, kind, mime, size, created_at) VALUES(?,?,?,?,?)",
            (uid, kind, mime, size, now_iso()),
        )
        conn.commit()
    finally:
        conn.close()
    os.makedirs(os.path.join(data_dir(), "uploads", uid), exist_ok=True)
    return jsonify(upload_id=uid, chunk_size=CHUNK_SIZE, kind=kind), 201


@app.post("/api/uploads/<uid>/chunks/<int:idx>")
def api_upload_chunk(uid, idx):
    init_db()
    conn = get_db()
    try:
        up = conn.execute("SELECT * FROM uploads WHERE id=?", (uid,)).fetchone()
    finally:
        conn.close()
    if not up:
        return jsonify(error="업로드 세션을 찾을 수 없어요"), 404
    if idx < 0 or idx > 200:
        return jsonify(error="잘못된 조각 번호예요"), 400

    ctype = (request.content_type or "").lower()
    raw = b""
    if "application/json" in ctype:
        data = request.get_json(silent=True) or {}
        b64 = data.get("b64")
        if not isinstance(b64, str) or not b64:
            return jsonify(error="b64 데이터가 필요해요"), 400
        try:
            raw = base64.b64decode(b64)
        except Exception:
            return jsonify(error="base64를 읽을 수 없어요"), 400
    else:
        raw = request.get_data(cache=False)

    if not raw:
        return jsonify(error="빈 조각이에요"), 400
    if len(raw) > CHUNK_SIZE:
        return jsonify(error="한 조각은 160KB 이하여야 해요"), 413

    udir = os.path.join(data_dir(), "uploads", uid)
    os.makedirs(udir, exist_ok=True)
    with open(os.path.join(udir, f"{idx:04d}.part"), "wb") as f:
        f.write(raw)
    return jsonify(ok=True, idx=idx, size=len(raw))


@app.post("/api/uploads/<uid>/complete")
def api_upload_complete(uid):
    init_db()
    conn = get_db()
    try:
        up = conn.execute("SELECT * FROM uploads WHERE id=?", (uid,)).fetchone()
    finally:
        conn.close()
    if not up:
        return jsonify(error="업로드 세션을 찾을 수 없어요"), 404
    udir = os.path.join(data_dir(), "uploads", uid)
    if not os.path.isdir(udir):
        return jsonify(error="업로드 조각이 없어요"), 400
    parts = [f for f in os.listdir(udir) if f.endswith(".part")]
    indexed = []
    for f in parts:
        try:
            indexed.append((int(f[:4]), f))
        except ValueError:
            continue
    indexed.sort()
    if not indexed:
        return jsonify(error="업로드된 조각이 없어요"), 400
    if [i for i, _ in indexed] != list(range(len(indexed))):
        return jsonify(error="업로드 조각이 빠져 있어요"), 400

    kind = up["kind"]
    max_size = MAX_SIZES.get(kind, MAX_SIZES["image"])
    total = sum(os.path.getsize(os.path.join(udir, f)) for _, f in indexed)
    if total <= 0 or total > max_size:
        shutil.rmtree(udir, ignore_errors=True)
        return jsonify(error="파일 용량이 제한을 넘었어요"), 400

    mid = "m-" + uuid.uuid4().hex[:12]
    out_path = os.path.join(data_dir(), "media", mid)
    with open(out_path, "wb") as out:
        for _, f in indexed:
            with open(os.path.join(udir, f), "rb") as src:
                shutil.copyfileobj(src, out)

    # Supabase Storage 에도 원본을 올려 Render 로컬 디스크가 비워져도 파일이 남게 합니다.
    if storage_enabled():
        with open(out_path, "rb") as f:
            blob = f.read()
        if not storage_upload(mid, blob, up["mime"]):
            try:
                os.remove(out_path)
            except OSError:
                pass
            shutil.rmtree(udir, ignore_errors=True)
            return jsonify(error="영구 저장소에 파일을 올리지 못했어요. 잠시 후 다시 시도해주세요"), 502

    chunks = (total + CHUNK_SIZE - 1) // CHUNK_SIZE
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO media(id, mime, size, chunks, kind, created_at) VALUES(?,?,?,?,?,?)",
            (mid, up["mime"], total, chunks, kind, now_iso()),
        )
        conn.commit()
        mrow = conn.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
    finally:
        conn.close()
    shutil.rmtree(udir, ignore_errors=True)
    return jsonify(media=media_dict(mrow)), 201


@app.get("/api/media/<media_id>")
def api_media(media_id):
    init_db()
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return jsonify(error="미디어를 찾을 수 없어요"), 404
    # 로컬에 없으면 Supabase Storage 에서 내려받아 캐시합니다(재시작·재배포 대비).
    path = ensure_local_media(media_id)
    if not path:
        return jsonify(error="미디어 파일이 없어요"), 404
    size = os.path.getsize(path)
    idx = request.args.get("i", default=None, type=int)
    if idx is None:
        if size > CHUNK_SIZE:
            return jsonify(error="조각 단위로 받아가세요 (?i=0)"), 400
        with open(path, "rb") as f:
            data = f.read()
    else:
        start = idx * CHUNK_SIZE
        if idx < 0 or start >= size:
            return jsonify(error="조각 범위를 벗어났어요"), 404
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(CHUNK_SIZE)
    resp = Response(data, mimetype=row["mime"])
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


# ---------------------------------------------------------------------------
# routes: 광고 문의 (이용자 → 운영자)
# ---------------------------------------------------------------------------
INQUIRY_CATS = ["동물병원", "애견미용실", "펫카페", "펫샵", "기타"]


@app.post("/api/inquiries")
def api_inquiry_create():
    init_db()
    data = request.get_json(silent=True) or {}
    shop = " ".join(str(data.get("shop_name") or "").split())[:60]
    category = str(data.get("category") or "기타").strip()
    region = " ".join(str(data.get("region") or "").split())[:40]
    contact = " ".join(str(data.get("contact") or "").split())[:60]
    message = str(data.get("message") or "").strip()[:1000]
    if not shop:
        return jsonify(error="가게 이름을 입력해주세요"), 400
    if not contact:
        return jsonify(error="연락처(전화번호 또는 이메일)를 입력해주세요"), 400
    if category not in INQUIRY_CATS:
        category = "기타"
    iid = "q-" + uuid.uuid4().hex[:10]
    conn = get_db()
    try:
        conn.execute(
            """INSERT INTO inquiries(id, shop_name, category, region, contact, message, created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (iid, shop, category, region, contact, message, now_iso()),
        )
        conn.commit()
        return jsonify(ok=True, id=iid), 201
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# routes: ads (admin)
# ---------------------------------------------------------------------------
AD_COLORS = ["coral", "pink", "mint", "blue", "purple", "amber"]


def ad_fields(data, existing=None):
    e = dict(existing) if existing else {
        "name": "", "category": "동물병원", "region": "전국", "headline": "",
        "description": "", "offer": "", "phone": "", "color": "coral",
        "price": 30000, "active": 1,
    }
    for k in ("name", "category", "region", "headline", "description", "offer", "phone"):
        if k in data:
            e[k] = str(data.get(k) or "").strip()[:120]
    if "color" in data:
        e["color"] = data.get("color") if data.get("color") in AD_COLORS else "coral"
    if "price" in data:
        try:
            e["price"] = max(0, min(10_000_000, int(data.get("price") or 0)))
        except (TypeError, ValueError):
            pass
    if "active" in data:
        e["active"] = 1 if data.get("active") else 0
    return e


@app.post("/api/ads")
def api_ad_create():
    init_db()
    denied = require_admin()
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    f = ad_fields(data)
    if not f["name"] or not f["headline"]:
        return jsonify(error="가게 이름과 광고 문구를 입력해주세요"), 400
    aid = "ad-" + uuid.uuid4().hex[:10]
    conn = get_db()
    try:
        conn.execute(
            """INSERT INTO ads(id, name, category, region, headline, description, offer, phone, color,
               price, active, clicks, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (aid, f["name"], f["category"], f["region"], f["headline"], f["description"],
             f["offer"], f["phone"], f["color"], f["price"], f["active"], 0, now_iso()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM ads WHERE id=?", (aid,)).fetchone()
        return jsonify(ad=ad_json(row)), 201
    finally:
        conn.close()


@app.patch("/api/ads/<aid>")
def api_ad_update(aid):
    init_db()
    denied = require_admin()
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM ads WHERE id=?", (aid,)).fetchone()
        if not row:
            return jsonify(error="광고를 찾을 수 없어요"), 404
        f = ad_fields(data, dict(row))
        if not f["name"] or not f["headline"]:
            return jsonify(error="가게 이름과 광고 문구를 입력해주세요"), 400
        conn.execute(
            """UPDATE ads SET name=?, category=?, region=?, headline=?, description=?, offer=?,
               phone=?, color=?, price=?, active=? WHERE id=?""",
            (f["name"], f["category"], f["region"], f["headline"], f["description"], f["offer"],
             f["phone"], f["color"], f["price"], f["active"], aid),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM ads WHERE id=?", (aid,)).fetchone()
        return jsonify(ad=ad_json(row))
    finally:
        conn.close()


@app.delete("/api/ads/<aid>")
def api_ad_delete(aid):
    init_db()
    denied = require_admin()
    if denied:
        return denied
    conn = get_db()
    try:
        row = conn.execute("SELECT id FROM ads WHERE id=?", (aid,)).fetchone()
        if not row:
            return jsonify(error="광고를 찾을 수 없어요"), 404
        conn.execute("DELETE FROM ads WHERE id=?", (aid,))
        conn.commit()
        return jsonify(ok=True, id=aid)
    finally:
        conn.close()


@app.post("/api/ads/<aid>/click")
def api_ad_click(aid):
    init_db()
    conn = get_db()
    try:
        row = conn.execute("SELECT id, clicks FROM ads WHERE id=?", (aid,)).fetchone()
        if not row:
            return jsonify(error="광고를 찾을 수 없어요"), 404
        conn.execute("UPDATE ads SET clicks = clicks + 1 WHERE id=?", (aid,))
        conn.commit()
        clicks = conn.execute("SELECT clicks FROM ads WHERE id=?", (aid,)).fetchone()["clicks"]
        return jsonify(id=aid, clicks=clicks)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# routes: admin (신고·문의·운영 요약)
# ---------------------------------------------------------------------------
@app.get("/api/admin/check")
def api_admin_check():
    init_db()
    denied = require_admin()
    if denied:
        return denied
    conn = get_db()
    try:
        posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        comments = conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        ads = conn.execute("SELECT COUNT(*) FROM ads").fetchone()[0]
        reports = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        inquiries = conn.execute("SELECT COUNT(*) FROM inquiries").fetchone()[0]
        return jsonify(
            ok=True,
            stats={"posts": posts, "comments": comments, "users": users,
                   "ads": ads, "reports": reports, "inquiries": inquiries},
        )
    finally:
        conn.close()


@app.get("/api/reports")
def api_reports():
    init_db()
    denied = require_admin()
    if denied:
        return denied
    conn = get_db()
    try:
        rows = conn.execute(
            """SELECT r.id, r.post_id, r.reason, r.created_at, p.pet_name, p.title, p.category, p.author, p.region
               FROM reports r LEFT JOIN posts p ON p.id = r.post_id
               ORDER BY r.created_at DESC"""
        ).fetchall()
        return jsonify(reports=[dict(r) for r in rows])
    finally:
        conn.close()


@app.get("/api/inquiries")
def api_inquiries():
    init_db()
    denied = require_admin()
    if denied:
        return denied
    conn = get_db()
    try:
        rows = conn.execute("SELECT * FROM inquiries ORDER BY created_at DESC").fetchall()
        return jsonify(inquiries=[dict(r) for r in rows])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 정적 파일 (www) — 웹 버전과 Capacitor 앱이 같은 폴더를 씁니다.
# ---------------------------------------------------------------------------
@app.get("/")
def serve_index():
    return send_from_directory(WEB_DIR, "index.html")


@app.get("/<path:filename>")
def serve_static(filename):
    if filename.startswith("api/") or ".." in filename:
        return jsonify(error="not found"), 404
    full = os.path.join(WEB_DIR, filename)
    if os.path.isfile(full):
        return send_from_directory(WEB_DIR, filename)
    # 확장자가 없는 경로는 앱 화면으로 보내고, 없는 파일은 404
    if "." not in os.path.basename(filename):
        return send_from_directory(WEB_DIR, "index.html")
    return jsonify(error="not found"), 404


@app.errorhandler(413)
def request_too_large(e):
    return jsonify(error="업로드 조각이 너무 커요"), 413


if __name__ == "__main__":
    port = int(os.environ.get("PORT") or 5057)
    host = os.environ.get("HOST") or "0.0.0.0"
    if not ADMIN_TOKEN:
        print("[pet-town] ADMIN_TOKEN 이 없어 관리자 기능(광고·신고·문의)이 잠겨 있습니다.")
    print(f"[pet-town] http://{host}:{port}  (www={WEB_DIR}, data={data_dir()})")
    app.run(host=host, port=port, debug=False)

