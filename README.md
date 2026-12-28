# 우리동네 댕냥자랑 🐾

동네 반려동물 자랑 커뮤니티 — **웹 + Flask 백엔드 + Capacitor 안드로이드 앱**을 한 폴더에 담은 독립 실행 프로젝트입니다.

피클(Pickle) 앱 안의 미니앱으로 만들었던 `mini-apps/pet-town/` 를, 피클 환경 변수나 내부 저장소에 기대지 않고 **일반 서버에 올려 누구나 가입 없이 쓰고, 구글 플레이스토어에 낼 수 있는 형태**로 다시 구성했습니다.

---

## 1. 폴더 구성

```
pet-town-app/
├─ server/
│  ├─ app.py               # Flask + SQLite 백엔드 (www 정적 파일도 함께 서빙)
│  ├─ requirements.txt     # Flask, gunicorn
│  └─ .env.example         # 환경 변수 예시 (ADMIN_TOKEN, DATA_DIR, CORS_ORIGINS)
├─ www/
│  ├─ index.html           # 프론트엔드 전체 (원본 미니앱 UI 그대로 + 독립화 수정)
│  ├─ js/config.js         # ★ 배포 전 고칠 곳: apiBase, contactEmail, appVersion
│  ├─ manifest.json        # 웹 버전 "홈 화면에 추가"용 매니페스트
│  ├─ icon-192.png, icon-512.png
│  ├─ privacy-policy.html  # 개인정보처리방침 (한국어)
│  ├─ terms.html           # 이용약관 (UGC 신고·차단 규정 포함)
│  └─ img/pet1~12.jpg      # 예시 사진 12장
├─ package.json            # Capacitor 8 (Android targetSDK 36)
├─ capacitor.config.json   # appId com.donghyeon.pettown / appName 우리동네 댕냥자랑
├─ .github/workflows/
│  └─ build-android.yml    # 푸시하면 디버그 APK + 릴리즈 AAB 자동 빌드
├─ PLAY_STORE_KIT.md       # 플레이스토어 출시 단계별 안내 + 스토어 문구 초안
└─ assets/                 # 스토어 등록용 아이콘 · 그래픽 이미지
```

---

## 2. 로컬에서 바로 실행 (웹 버전)

```bash
cd server
python3 -m venv .venv && source .venv/bin/activate   # 선택
pip install -r requirements.txt
ADMIN_TOKEN=내가정한암호 python app.py
```

브라우저에서 **http://localhost:5057** 을 열면 바로 동작합니다.
첫 실행 때 `server/data/pettown.db` 가 만들어지고, 예시 동네 12곳·게시물 22개(우리 집 고양이 「뭉이」 글 포함)·광고 6개가 자동으로 채워집니다.

| 환경 변수 | 기본값 | 설명 |
|---|---|---|
| `PORT` | `5057` | 수신 포트 |
| `HOST` | `0.0.0.0` | 바인딩 주소 |
| `DATA_DIR` | `server/data` | SQLite + 업로드 사진·영상 보관 위치 |
| `WEB_DIR` | `../www` | 정적 파일 폴더 |
| `ADMIN_TOKEN` | 없음 | 관리자 암호. 비우면 광고·신고·문의 관리 API 가 모두 잠김 |
| `CORS_ORIGINS` | `*` | 허용 오리진(쉼표 구분). Capacitor 앱은 `*` 로 두면 됩니다 |
| `SEED_DEMO` | `1` | 첫 실행 때 예시 게시물 22개·광고 6개를 채울지. `0` 이면 동네 목록만 있는 빈 앱 |
| `DATABASE_URL` | 없음 | PostgreSQL 연결 문자열. 설정하면 SQLite 대신 PostgreSQL 에 저장(미설정 시 기존 SQLite 그대로). Supabase 는 IPv4 호환 **Session pooler** URI 를 쓰면 됩니다 |
| `SUPABASE_URL` | 없음 | Supabase 프로젝트 URL. `SUPABASE_SERVICE_ROLE_KEY` 와 같이 설정하면 업로드 사진·영상을 Supabase Storage 에 영구 보관 |
| `SUPABASE_SERVICE_ROLE_KEY` | 없음 | Supabase secret(service_role) 키. **호스팅 환경변수에만** 넣고 저장소·채팅에 남기지 마세요 |
| `SUPABASE_BUCKET` | `pet-media` | 사진·영상 보관 버킷 이름(public, 파일당 최대 50MB) |

### 운영용 실행 (gunicorn)

```bash
cd server
gunicorn -w 2 -b 0.0.0.0:$PORT "app:app" --timeout 120
```

> 무료 호스팅(Render Free)처럼 영구 디스크가 없는 곳에서는 `DATABASE_URL`(PostgreSQL) + `SUPABASE_URL`·`SUPABASE_SERVICE_ROLE_KEY`(Storage)를 설정해 주세요. 그러면 재배포·재시작 후에도 글·사진·영상이 그대로 남습니다. 셋 다 비어 있으면 기존처럼 `DATA_DIR` 안의 SQLite 파일과 로컬 파일을 씁니다.

---

## 3. API 요약

모든 경로는 `/api/` 아래에 있고 JSON 을 주고받습니다.
이용자 구분은 로그인 없이 **기기별 익명 ID** — 앱이 보내는 `X-User` 헤더(또는 `Authorization: Bearer <id>`)입니다. 닉네임은 `X-Nickname` 헤더 또는 `POST /api/profile`.

| 기능 | 메서드 · 경로 |
|---|---|
| 서버 상태 | `GET /api/health` |
| 전체 데이터(동네·게시물·댓글·광고) | `GET /api/load` |
| 내 좋아요·내 댓글 | `GET /api/mine` |
| 내 닉네임 조회 / 저장 | `GET`·`POST /api/profile` |
| 좋아요 토글 | `POST /api/posts/<id>/like` |
| 글 작성(자랑/정보) | `POST /api/posts` |
| 내 글 삭제 | `DELETE /api/posts/<id>` |
| 게시물 신고 | `POST /api/posts/<id>/report` |
| 댓글 조회 / 작성 / 삭제 | `GET`·`POST /api/posts/<id>/comments`, `DELETE /api/comments/<id>` |
| 동네(동) 추가 | `POST /api/regions` |
| 사진·영상 업로드(160KB 조각) | `POST /api/uploads/start` → `/chunks/<i>` → `/complete` |
| 미디어 조각 받기 | `GET /api/media/<id>?i=<n>` |
| 광고 문의 접수 | `POST /api/inquiries` |
| 광고 등록·수정·삭제(관리자) | `POST`·`PATCH`·`DELETE /api/ads[/<id>]` + `X-Admin-Token` |
| 광고 클릭 집계 | `POST /api/ads/<id>/click` |
| 관리자 확인 + 운영 요약 | `GET /api/admin/check` |
| 신고 목록 / 문의 목록(관리자) | `GET /api/reports`, `GET /api/inquiries` |

CORS 는 `OPTIONS` 프리플라이트까지 처리하며, `X-User`·`X-Nickname`·`X-Admin-Token` 헤더를 허용합니다.

---

## 4. 원본 미니앱에서 바꾼 점

1. **피클 의존 제거** — `prompt:` 링크(피클에게 광고 문의)를 **앱 안의 광고 문의 양식 + 이메일**로 교체. 문의는 서버 DB(`inquiries`)에 쌓이고 관리자 화면에서 확인합니다.
2. **서버 주소 설정** — `www/js/config.js` 의 `apiBase` 로 지정하거나, 앱 안 **👤 내 정보 → 서버 주소**에서 바꿀 수 있습니다(기기별 저장). 비워 두면 같은 서버를 그대로 씁니다.
3. **익명 사용자** — 기기마다 `u-xxxx` ID 를 만들어 모든 요청에 `X-User` 로 보냅니다. 닉네임은 👤 화면에서 설정.
4. **관리자 모드 잠금** — 원본은 누구나 광고를 추가/삭제할 수 있었습니다. 이제 서버 `ADMIN_TOKEN` 을 넣어야 하고, 앱에서는 ⚙️ 를 눌러 암호를 입력해야 열립니다.
5. **UGC 안전 기능 추가(플레이스토어 필수)** — 게시물 `⋯` 메뉴에서 **신고**, **작성자 숨기기**, **내 글 삭제**. 신고는 서버에 쌓여 관리자 목록에서 확인·삭제할 수 있습니다.
6. **약관·정책 페이지** — `privacy-policy.html`, `terms.html` 추가(한국어).
7. **Capacitor 대응** — 안드로이드 WebView(`https://localhost`)에서도 외부 서버 API 를 호출하도록 CORS·절대 URL 처리, 첫 실행 시 서버 주소 설정 화면 안내, 안전영역(`env(safe-area-inset-*)`) 유지.

유지된 원본 기능: 시/도 → 시/군/구 → 동 분류와 동 직접 추가, 반려동물 5종 등록, 사진 압축 업로드·15초 영상 업로드, 좋아요, 댓글, 매월 동네 TOP 7(포디움), 정보방(카테고리·주제), 동네 광고(병원·미용실·펫카페)와 광고 관리자·수익 시뮬레이션.

---

## 5. 안드로이드 앱 빌드

### 방법 A — GitHub Actions (권장, 설치 없이)

1. 이 폴더를 GitHub 저장소에 올립니다(`android/`, `node_modules/` 는 .gitignore 로 제외).
2. `Actions → Build Android (APK / AAB) → Run workflow` 또는 main 브랜치에 푸시.
3. 끝나면 아티팩트에서 내려받습니다.
   - `app-debug-apk` → `app-debug.apk` : 폰에 바로 설치해 테스트
   - `app-release-aab` → `app-release.aab` : 플레이스토어 업로드용

### 방법 B — 내 PC에서

```bash
npm install
npx cap add android          # 최초 1회 (android/ 폴더 생성)
npx cap sync android         # www/ 수정 후마다
npx capacitor-assets generate --android   # 최초 1회: 기본 Capacitor 로고를 우리 아이콘으로 교체
npx cap open android         # Android Studio 열기 → Run
```

필요 환경: **Node 22+, JDK 21, Android SDK 36** (Capacitor 8 기준, targetSDK 36 — 2026년 8월 31일 이후 구글 플레이 요구사항 충족).

### 서버 주소 연결

앱은 설치 직후 서버 주소를 묻습니다. 미리 넣어 두려면 `www/js/config.js` 를 고치고 `npx cap sync android`:

```js
window.PET_TOWN_CONFIG = {
  apiBase: "https://내-서버주소.onrender.com",
  contactEmail: "help@내도메인.com",
  appVersion: "1.0.0"
};
```

HTTP(비암호화) 서버는 안드로이드에서 차단됩니다. 반드시 **https** 주소를 넣으세요.
(개발 중 로컬 http 서버를 쓸 때만 `capacitor.config.json` 의 `server.cleartext` 를 `true` 로.)

---

## 6. 검증 기록 (2026-12-17)

임시 포트(5099)·임시 데이터 폴더로 실제 서버를 띄워 확인했습니다.

| 점검 | 결과 |
|---|---|
| `GET /api/health` | 200 · `{"ok":true,"posts":21,...}` |
| `GET /api/load` | 200 · 게시물 21, 동네 12, 광고 6 |
| `POST /api/posts/seed-01/like` | 200 · `{"liked":true,"likes":88}` |
| `GET /` (정적 index) | 200 · HTML 반환 |
| `GET /img/pet1.jpg` | 200 · `image/jpeg` |
| `OPTIONS /api/load` (CORS) | 204 · `Access-Control-Allow-*` 헤더 확인 |
| `POST /api/ads` (토큰 없음) | 401 · 차단 확인 |
| `POST /api/ads` (토큰 있음) | 201 · 광고 생성 |
| `POST /api/inquiries` | 201 · 문의 저장 |
| 글 작성 → 내 글 삭제 | 201 → 200 · 삭제 확인 |
| 남의 글 삭제 시도 | 403 · 차단 확인 |
| 닉네임 저장 → 댓글·글 작성자 자동 적용 | 200 · `댕냥이집사` 로 표시 |
| 게시물 신고 → 관리자 신고 목록 | 201 → 200 · 목록에 신고 1건 |
| `SEED_DEMO=0` 빈 앱 시작 | 게시물 0 · 동네 12 · 광고 0 |
| 압축본을 새로 풀어 재실행 | `/`, `/api/load`, `/privacy-policy.html`, 이미지 모두 200 |
| `GET /api/admin/check` | 200 · 통계 반환 |
| 없는 이미지 요청 | 404 (index.html 로 새지 않음) |

서버 프로세스는 테스트 후 종료했습니다. `.github/workflows/build-android.yml` 은 PyYAML 로 문법 검증을 마쳤습니다(안드로이드 SDK 가 없는 환경이라 실제 APK 빌드는 GitHub Actions 에서 처음 수행됩니다).

---

## 7. 다음 단계

출시까지 남은 일은 **PLAY_STORE_KIT.md** 에 순서대로 정리해 두었습니다.
요약하면 ① 서버 호스팅(HTTPS + 영구 디스크) ② `www/js/config.js` 에 주소 입력 ③ GitHub 에 올려 APK/AAB 받기 ④ 플레이 개발자 계정($25) 등록 ⑤ 스토어 등록정보·데이터 보안 양식 작성 ⑥ 비공개 테스트 12명 × 14일 ⑦ 프로덕션 신청.
