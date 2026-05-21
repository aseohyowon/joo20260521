# KIS Open API 주식 자동매매 텔레그램 봇

한국투자증권 KIS Open API와 텔레그램 봇을 연결한 Python 자동매매 예제입니다. 기본값은 반드시 모의투자와 안전모드입니다.

## 주요 안전장치

- 기본값: `KIS_ENV=paper`, `SAFE_MODE=True`
- `/buy`, `/sell` 명령은 즉시 주문하지 않고 `pending_order`만 저장합니다.
- 실제 주문 실행은 `/confirm` 또는 텔레그램 확인 버튼 이후에만 시도합니다.
- `SAFE_MODE=True`이면 KIS 주문 API를 호출하지 않고 주문 로그만 저장합니다.
- 실계좌 주문은 `.env`에서 `KIS_ENV=real` 및 `SAFE_MODE=False`를 명시해야만 가능합니다.
- 하루 최대 주문 횟수, 하루 최대 손실률, 종목당 최대 매수금, 장 운영시간 검사를 포함합니다.
- `ma_cross_strategy`는 모의투자 전용 전략이며 신호 발생 후에도 `/confirm` 전에는 주문하지 않습니다.

## 설치 방법

```bash
cd stock-bot
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

macOS/Linux:

```bash
source .venv/bin/activate
```

## `.env` 설정 방법

`.env.example`을 참고해 `.env` 파일을 만드세요.

```env
SAFE_MODE=True
KIS_ENV=paper
KIS_APP_KEY=your_paper_app_key
KIS_APP_SECRET=your_paper_app_secret
KIS_ACCOUNT_NO=12345678
KIS_ACCOUNT_PRODUCT_CODE=01
TELEGRAM_BOT_TOKEN=123456789:replace_me
TELEGRAM_ALLOWED_USER_IDS=
DAILY_MAX_ORDERS=5
DAILY_MAX_LOSS_RATE=0.03
MAX_BUY_AMOUNT_PER_SYMBOL=1000000
MARKET_OPEN=09:00
MARKET_CLOSE=15:30
DB_PATH=stock_bot.sqlite3
```

민감정보는 코드에 넣지 말고 `.env`에만 저장하세요. `.env.example`에는 실제 키를 넣지 않습니다.

## 텔레그램 봇 만드는 방법

1. 텔레그램에서 `@BotFather`를 검색합니다.
2. `/newbot`을 입력하고 봇 이름과 사용자명을 정합니다.
3. 발급받은 Bot Token을 `.env`의 `TELEGRAM_BOT_TOKEN`에 넣습니다.
4. 특정 사용자만 허용하려면 본인의 Telegram user ID를 `TELEGRAM_ALLOWED_USER_IDS=123456789`처럼 넣습니다.

## KIS Open API 모의투자 키 발급 방법

1. [KIS Developers](https://apiportal.koreainvestment.com/)에 접속합니다.
2. 로그인 후 API 신청 메뉴에서 Open API 서비스를 신청합니다.
3. 모의투자 계좌와 모의투자용 App Key/App Secret을 발급받습니다.
4. `.env`에 모의투자 키, 계좌번호 8자리, 계좌상품코드 보통 `01`을 입력합니다.

한국투자증권 개발자센터는 REST 방식이 계좌의 App Key/App Secret으로 토큰을 발급받고 REST API를 호출하는 구조라고 안내합니다. API별 TR ID나 필드는 변경될 수 있으니 운영 전 KIS Developers의 최신 문서를 확인하세요.

## 실행 방법

```bash
python main.py
```

## 웹 대시보드 실행

대시보드는 로컬 전용 관리자 화면입니다.

```bash
python dashboard.py
```

브라우저에서 접속:

```text
http://127.0.0.1:9999/dashboard
```

제공 경로:

- `/dashboard` - 관리자 화면
- `/api/status` - JSON 상태 API

처음 버전은 `127.0.0.1` 로컬 전용으로만 실행하세요. 외부에 공개하려면 반드시 인증, 방화벽, HTTPS, 접근 로그, IP 제한을 추가해야 합니다.

## 텔레그램 명령어

- `/start` - 봇 시작
- `/help` - 명령어 보기
- `/price 005930` - 현재가 조회
- `/balance` - 잔고 조회
- `/watch add 005930` - 관심종목 추가
- `/watch remove 005930` - 관심종목 삭제
- `/buy 005930 10 market` - 삼성전자 10주 시장가 매수 요청
- `/sell 005930 10 market` - 삼성전자 10주 시장가 매도 요청
- `/buy 005930 10 limit 70000` - 지정가 매수 요청
- `/confirm` - 마지막 주문 실행
- `/cancel` - 마지막 주문 취소
- `/status` - 프로그램 상태 확인
- `/risk` - 리스크 설정 확인
- `/setrisk 0.03 0.05` - 손절 3%, 익절 5% 조건 저장
- `/strategy ma_cross on` - 5/20 이동평균 골든크로스 전략 켜기
- `/strategy ma_cross off` - 5/20 이동평균 골든크로스 전략 끄기
- `/signal 005930` - 현재 전략 신호 확인
- `/backtest 005930` - 최근 6개월 간단 백테스트
- `/scan` - 종목 유니버스 스캔 후 후보 상위 10개 출력
- `/scan kospi` - 코스피 후보 출력
- `/scan kosdaq` - 코스닥 후보 출력
- `/candidates` - 현재 후보 종목 목록
- `/why 005930` - 후보 선정 이유 출력
- `/remove 005930` - 후보에서 제거

## ma_cross_strategy

매수 조건:

- 5일 이동평균선이 20일 이동평균선을 상향 돌파
- 현재가가 20일 이동평균선 위
- 거래량이 최근 5일 평균 거래량보다 크면 `strong` 신호

매도 조건:

- 5일 이동평균선이 20일 이동평균선을 하향 이탈
- 보유 종목의 매수가 대비 -3% 손절
- 보유 종목의 매수가 대비 +6% 익절

전략을 켜면 봇이 5분마다 `strong_candidate`만 스캔합니다. 매수/매도 신호가 발생하면 텔레그램으로 알림을 보내고 `pending_order`만 생성합니다. 실제 주문 처리는 `/confirm` 또는 확인 버튼을 눌러야 진행됩니다.

## 종목 선정 필터

`/scan`은 `stock_universe.csv`가 있으면 그 파일의 종목을 스캔합니다. 없으면 `stock_universe.example.csv`의 샘플 종목을 사용합니다. 대량 전체시장 스캔은 API 호출 제한이 있으므로 CSV 유니버스를 작게 시작한 뒤 점진적으로 늘리는 것을 권장합니다.

CSV 컬럼 예시:

```csv
symbol,name,market,security_type,is_managed,is_halted,market_cap,latest_quarter_revenue,capital_impairment_years,consecutive_losses
005930,삼성전자,kospi,common,false,false,400000000000000,70000000000000,0,0
```

필터 조건:

- 코스피/코스닥 보통주 대상
- ETF, ETN, 스팩, 우선주, 관리종목, 거래정지 종목 제외
- 현재가 1,000원 이상
- 시가총액 1,000억 원 이상
- 최근 20일 평균 거래대금 30억 원 이상
- 최근 20일 평균 거래량이 너무 적은 종목 제외
- 최근 60일 신고가 대비 -30% 이상 하락 제외
- 당일 +20% 이상 급등 제외
- CSV에 재무 컬럼이 있으면 매출/자본잠식/적자 지속 위험 반영

점수 60점 이상은 `candidate`, 75점 이상은 `strong_candidate`입니다. 자동 신호 알림은 `strong_candidate`만 대상으로 합니다.

## 주문 로그

주문 요청 및 실행 결과는 SQLite DB의 `order_logs` 테이블에 저장됩니다. 전략 신호는 `strategy_signals`, 종목 후보는 `candidates` 테이블에 저장됩니다. 기본 DB 파일은 `stock_bot.sqlite3`입니다.

## 주의사항

이 프로젝트는 자동매매 프로그램의 시작점입니다. 실제 투자에 사용하기 전에 모의투자에서 충분히 검증하고, KIS API의 최신 호출 제한과 주문 가능 시간을 확인하세요. 투자 손실에 대한 책임은 사용자 본인에게 있습니다.
