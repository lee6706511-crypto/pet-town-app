/*
 * 우리동네 댕냥자랑 — 앱 설정
 * ------------------------------------------------------------
 * 배포할 때 이 파일만 고치면 됩니다. 고친 뒤에는 `npx cap sync android` 를
 * 다시 실행해야 설치용 앱(APK) 안에도 반영됩니다.
 *
 *   apiBase       백엔드 주소. 비워 두면 이 페이지를 내려준 서버를 그대로 씁니다.
 *                 (예: "https://pettown-api.onrender.com" — 끝에 / 는 없어도 됩니다)
 *   contactEmail  광고 문의 메일 주소. 비우면 메일 버튼이 숨겨집니다.
 *   appVersion    화면 아래에 보이는 버전. 스토어에 올린 버전과 맞춰 주세요.
 *
 * 설치한 앱에서는 첫 실행 때 "서버 주소 설정" 화면이 떠서 여기에 적은 주소가
 * 기본값으로 들어갑니다. 사용자가 나중에 바꾸면 그 기기 설정이 우선합니다.
 */
window.PET_TOWN_CONFIG = {
  apiBase: "https://pet-town-server.onrender.com",
  contactEmail: "lee6706@naver.com",
  appVersion: "1.0.0"
};
