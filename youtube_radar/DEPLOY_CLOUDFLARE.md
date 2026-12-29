# `radar.gyeolstudio.app` Cloudflare Pages 배포 체크리스트

모바일/폴드 접속 시 `mobile.html`(5탭·2열·스와이프·게시판·회원전용)로 자동 이동하고, PC 접속 시 `index.html`로 열리며 **Supabase(`yt_radar_*`)**와 실시간 동기화됩니다.

## 1. GitHub 저장소에 푸시 & Secrets 등록
1. 변경된 코드를 `github.com/VocadoA/traffic_lights` (`main` 브랜치)에 커밋·푸시합니다.
2. GitHub 저장소 **Settings → Secrets and variables → Actions**에 아래 3개를 등록합니다.
   - `YOUTUBE_API_KEY`: 기존 `.env`의 YouTube Data API v3 키
   - `SUPABASE_URL`: `https://frbraqgcozrtirjxrdxm.supabase.co`
   - `SUPABASE_SERVICE_ROLE_KEY`: Supabase 대시보드 → Project Settings → API의 `service_role` / `secret` 키
   - *(선택)* `GEMINI_API_KEY`: 추후 AI 요약/필터 사용 시 추가

## 2. Cloudflare Pages 프로젝트 생성
1. Cloudflare 대시보드 → **Workers & Pages → Create → Pages → Connect to Git** → `VocadoA/traffic_lights` 선택
2. 빌드 설정 (중요):
   - **Framework preset**: `None`
   - **Root directory**: `youtube_radar`
   - **Build command**: *(비워 두기)*
   - **Build output directory**: `.`
3. **Settings → Environment variables (Production)**에 Secret으로 등록:
   - `SUPABASE_URL`: `https://frbraqgcozrtirjxrdxm.supabase.co`
   - `SUPABASE_SERVICE_ROLE_KEY`: Supabase `service_role` / `secret` 키
   - *(선택 · 밖에서 `↻` 즉시 수집 버튼용)* `GITHUB_TOKEN`: Fine-grained PAT (`VocadoA/traffic_lights` 저장소 한정, `Actions: Read and write` 권한)
   - *(선택)* `GITHUB_REPO`: `VocadoA/traffic_lights` / `GITHUB_REF`: `main`

## 3. 커스텀 도메인 연결 (`radar.gyeolstudio.app`)
1. 해당 Pages 프로젝트 → **Custom domains → Set up a custom domain** → `radar.gyeolstudio.app` 입력
2. `gyeolstudio.app`이 같은 Cloudflare 계정에 있으면 DNS(CNAME)와 HTTPS가 자동으로 설정됩니다.

## 4. 1인 전용 보안 잠금 (Cloudflare Access · 권장)
1. Cloudflare 대시보드 → **Zero Trust → Access → Applications → Add an application → Self-hosted**
2. Application domain: `radar.gyeolstudio.app`
3. Policy: **Allow** → Include → **Emails** → 본인 이메일 1개만 입력
4. Session Duration: `1 month` (폴드 홈 화면 앱에서 매번 재로그인 방지)

## 완료 후 사용 팁
- **폴드/폰**: 크롬으로 `https://radar.gyeolstudio.app` 접속 → 로그인 통과 → `mobile.html` 자동 진입 → 메뉴 **`홈 화면에 추가`**
- **PC ↔ 폰 전환**: 모바일 상단 `🖥️` 버튼 / PC 상단 `📱 모바일` 버튼
- **주의**: 로컬 PC에서 `유튜브_레이더.bat`을 쓸 때도 같은 `SUPABASE_SERVICE_ROLE_KEY`를 `.env`에 넣으면 PC와 폰의 저장함·숨김함이 완전히 동기화됩니다.
