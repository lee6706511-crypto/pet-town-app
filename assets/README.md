# assets/ — 스토어·앱 아이콘

| 파일 | 용도 |
|---|---|
| `icon-512.png` | **플레이스토어 등록정보용** 앱 아이콘 (512×512) |
| `feature-graphic-1024x500.png` | **플레이스토어 그래픽 이미지** (1024×500) |
| `icon-only.png` | `@capacitor/assets` 가 안드로이드 런처 아이콘을 만들 때 쓰는 원본 (1024×1024) |
| `splash.png` | 앱 시작 화면(splash) 원본 (2732×2732) |

## 안드로이드 런처 아이콘·스플래시 적용하기

`npx cap add android` 로 `android/` 폴더를 만든 뒤, 한 번만 실행하면 됩니다.

```bash
npm install -D @capacitor/assets
npx capacitor-assets generate --android
npx cap sync android
```

`assets/` 폴더의 `icon-only.png`·`splash.png` 를 읽어 `android/app/src/main/res/` 아래
모든 해상도 아이콘·스플래시를 자동 생성합니다. (기본 Capacitor 로고가 사라집니다.)

색상 참고: 주색 `#FF6B45`, 보조 `#FFA63D`, 배경 `#FFF8F0`.

스크린샷(2~8장)은 폰에 앱을 설치한 뒤 직접 찍어 올리는 것을 권장합니다. `PLAY_STORE_KIT.md` 3장의 촬영 목록을 참고하세요.
