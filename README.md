# Telegram Chat Summarizer Bot (v1.18.0)

![Python](https://img.shields.io/badge/Python-3.13-blue?logo=python&logoColor=white)  ![AWS](https://img.shields.io/badge/AWS-Lambda%20%7C%20DynamoDB-orange?logo=amazon-aws&logoColor=white)  ![Gemini](https://img.shields.io/badge/AI-Google%20Gemini-8E75B2?logo=googlegemini&logoColor=white)  ![License](https://img.shields.io/badge/License-MIT-green)

> **"대화 30개가 300개처럼 느껴지는 바쁜 당신을 위해."**
>> 텔레그램 그룹 채팅방의 대화를 놓쳐도 걱정하지 마세요. AI가 핵심만 요약해 드립니다.


## 📖프로젝트 소개 (Introduction)

이 텔레그램 요약 봇은 카카오톡(KakaoTalk)의 요약 기능에서 영감을 받아, 텔레그램에서 누구나 쉽게 대화의 맥락을 파악할 수 있도록 돕는 봇을 개발했습니다.

서버리스(Serverless) 아키텍처를 채택하여, 24시간 서버를 켜둘 필요없이, 메시지가 올 때만 작동하여 유지비를 최소화하였습니다.

_[작동 영상 추가 예정]_

## ✨ 주요 기능 (Features)

- 실시간 대화 저장: 텔레그램의 웹훅을 통해 대화내용이 안전하게 저장됩니다. 저장된 메시지는 30일 뒤에 자동으로 삭제됩니다.(TTL) 텔레그램에서 지운 글도 봇은 알 수 없어 그때까지 남습니다.
- AI 요약: `/sum`(기본 100개, `/sum 200`처럼 개수 지정, 최대 500)으로 최근 대화를 Gemini가 한 줄 + 접힌 상세로 요약합니다.
- 답장으로 요약: 메시지에 답장으로 `/sum`을 치면 그 메시지부터 지금까지(최대 500개)를 요약합니다. 링크에 답장하면 그 링크만(유튜브는 영상, 그 밖은 페이지 본문), 사진·음성(5분 이하)에 답장하면 그것만 자세히 읽어 답장합니다.
- 다시 요약 버튼: 요약 아래 [최근 200개로 다시] [최근 500개로 다시] 버튼으로 숫자를 치지 않고 범위를 넓힙니다.
- 미디어 표식: 사진·동영상·음성·스티커·파일·투표·체크리스트는 `[사진] 캡션` 같은 표식으로 저장되어 요약 맥락에 들어갑니다.
- 전달·답장 맥락: 전달한 글은 원래 쓴 사람을, 답장은 누구의 어떤 글에 한 답인지를 모델에 알려 주어 남의 일이 전달한 사람의 일로 요약되지 않게 합니다.
- 링크 읽기: 요약할 때 최근 링크 10개의 페이지 제목·설명(유튜브는 제목·채널)을 가져와 맥락에 넣습니다. 공개 주소의 80·443 포트만 열고, 내부 주소는 막습니다.
- 사진·음성 읽기: 사진과 1분 이하 음성이 올라오면 작업 함수가 설명·받아쓰기를 만들어 그 메시지에 저장하고, 요약은 이를 씁니다. 아직 처리 중인 최근 것(사진 5장·음성 3개)은 요약할 때 직접 첨부합니다.
- 유튜브 미리 요약: 유튜브 링크가 올라오면 작업 함수(`MediaWorkerFunction`)가 비동기로 영상을 한 번 보고 짧은 요약과 자세한 메모를 DynamoDB에 저장합니다(공개 영상, 앞 20분). `/sum`은 짧은 요약을, 대화 봇은 메모를 읽습니다. 메모로 답할 수 없는 질문일 때만 대화 봇이 영상을 다시 봅니다.
- 방별 설정(`/settings`): 텔레그램 미니앱 설정 페이지에서 방 관리자가 말투(개조식·짧은 존댓말·반말), 어휘(원문·쉬운 말), 요약 초점(자동·수다·스터디·업무), 상세 분량(한 줄만·3·5·7줄, 펼친 채로), 기본 범위(50·100·200개·지난 요약 이후), 사진·음성·유튜브·링크 읽기를 고릅니다. 기본값은 지금 동작 그대로이고, 모델·온도·자유 지시문은 열지 않습니다.
- 내 메시지 제외(`/optout`, `/optin`): 멤버 본인만 켤 수 있고, 켜면 그 방에서 내 메시지를 저장·요약하지 않으며 저장돼 있던 것도 지웁니다. 남이 내 글을 전달해도 저장하지 않고, 답장으로 불러도 내 사진·음성·링크는 읽지 않습니다. 명령으로 치면 답이 방에 보이므로, 조용히 켜려면 `/settings` 화면에서 켭니다. 그때는 다른 사람에게 인원만 보입니다. 다만 요약에 내 말이 빠지므로 짐작할 수는 있습니다.
- 구글로 보내는 것: 사진·짧은 음성·유튜브 링크는 올라올 때, 글은 요약할 때 Gemini로 보냅니다. 구글은 악용을 살피려고 55일 동안 보관합니다.
- 대화 봇(선택): 두 번째 봇을 방에 넣으면 그 방의 에이전트로 일합니다. 이름을 부르거나 답장하면 대답하고, 필요하면 스스로 구글 검색, 링크·사진·음성·영상·PDF 읽기, 앞의 대화 찾기, 요약 봇에게 요약 시키기를 여러 번 이어서 합니다(한 번에 여섯 단계, 90초까지). 부르지 않으면 아무도 답하지 않은 질문에만 가끔 답하고, 이때는 구글 검색만 씁니다. 페르소나, 답 길이, 의견, 끼어드는 정도는 `/settings`에서 방마다 고릅니다.
- 대화 봇의 장기 기억: 대화 원문(30일)과 따로, 오래 알아 둘 것만 하나씩 저장합니다. 사람 글 100개마다, 그리고 새벽 5시에 읽고 적으며, 부르면서 "기억해"나 "그거 아니야"라고 하면 바로 고칩니다. 모델은 제안만 하고, 코드가 근거가 된 글과 말한 사람을 확인한 뒤 저장합니다. 본인에 대한 기억은 본인만 고치고, 고치기 전의 내용은 옛 기록으로 남습니다. `/memory`로 내 기억을 나만 보고 하나씩 지우며, `/forget`은 모두 지우고 더 적지 않습니다(`/remember`로 되돌림). `/optout`을 치거나 방에서 나가도 지웁니다.
- 방 일기: 대화 봇이 새벽 5시마다 지난 하루에 있었던 일을 세 줄까지 적어, 원문이 지워진 뒤에도 "지난달에 뭐 하기로 했지?"에 답합니다. 줄마다 근거가 된 글 번호와 나온 사람을 함께 저장하므로, `/forget`이나 `/optout`을 하면 그 사람이 나온 줄이 지워집니다. 약관을 알린 방에서만 적습니다. v1.14.0 전에 봇이 들어간 방은 작업 함수를 `{"task": "notice", "chat_id": "방 번호"}`로 한 번 불러 알린 뒤부터 적습니다.
- 대화 봇이 쓰는 텔레그램 기능: 지난 글을 찾으면 그 글에 답장을 달아 바로 갈 수 있게 하고, 부탁받으면 투표를 올리고 닫습니다. 말이 필요 없는 글에는 이모지 하나만 답니다(욕하거나 놀리는 이모지는 쓰지 않음).
- 약속과 알림: 대화 봇에게 "토요일 7시 강남에서 저녁, 준비물은 케이크랑 초"처럼 맡기면 약속 글을 올립니다. [감] [못 감] 버튼과 챙길 것 버튼을 누르면 그 글이 바로 고쳐지고, 시간 전에(말하지 않으면 모임은 1시간 전, 그 밖은 제시간에) 올 사람을 부르며 알립니다. 시각은 EventBridge Scheduler가 맞추고, 울릴 때 약속을 다시 읽으므로 바꾸거나 취소한 약속은 울리지 않습니다. 날짜와 요일은 코드가 확인합니다. 약속은 지나고 30일 뒤 지웁니다.
- 정기 작업: 대화 봇에게 "매일 아침 8시에 서울 날씨 알려 줘", "매주 월요일 9시에 이번 주 약속 알려 줘", "매주 금요일 점심 투표 올려 줘"처럼 맡기면 정한 때마다 스스로 합니다. 하루 한 번까지, 방마다 다섯 개까지입니다. 고치거나 그만두게 하는 것은 맡긴 사람과 방 관리자만 할 수 있고, 맡긴 사람이 방을 나가거나 `/optout`을 치면 지웁니다. 쓸 수 있는 도구는 검색, 링크 읽기, 지난 글과 기억 찾기, 투표와 약속 올리기, 요약 봇에게 시키기뿐이고, 기억을 고치거나 작업을 또 만들지는 못합니다. 예약은 늘 다음 한 번만 걸고, 끊기면 새벽 5시에 이어 붙입니다. 한 달 동안 글이 없는 방에서는 쉽니다.
- 쓴 토큰 기록: 모델을 부를 때마다 어디에 썼는지와 토큰 수만 로그에 남깁니다(대화 내용은 남기지 않음). `pwsh -File scripts/usage.ps1 -Days 7`로 하는 일마다 든 요금을 봅니다. 검색 요금은 따로입니다.
- 나만 보이는 답: 대화 봇의 `/memory`, `/forget`, `/remember`는 방에서 쳐도 나와 봇에게만 보입니다(텔레그램의 ephemeral 명령). 이 기능을 모르는 옛 앱에서는 명령이 방에 보이고, [내 기억 보기] 버튼을 누르면 나만 보입니다. 전달이 보장되지 않아 1:1 방에서 보는 길도 남겨 둡니다.
- 투표: 사람들이 답을 더하게 하거나, 끝날 때까지 결과를 숨길 수 있습니다. 숨긴 결과는 봇의 모델에게도 보이지 않습니다.
- UI/UX: 대기 메시지 및 에러 발생 시 사용자 알림 기능을 제공함.
- AWS Lambda의 서버리스 프리티어와 gemini api를 통해서 유지비용 최소화


## 🏗 아키텍처 (Architecture)

- **AWS Serverless Architecture (Event-Driven)**
```mermaid
graph LR
    User["User (Telegram)"] <-->|Message| TG[Telegram Server]
    TG <-->|Webhook| API[AWS API Gateway]
    API <-->|Event| Lambda["AWS Lambda (Python)"]
    
    subgraph "AWS Cloud"
        Lambda <-->|Save/Query| DDB["(DynamoDB)"]
    end
    
    subgraph "Google Cloud"
        Lambda <-->|Summary Request| AI[Gemini API]
    end
```

1.  **AWS API Gateway**: 텔레그램 웹훅 요청을 수신하는 단일 진입점.
2.  **AWS Lambda(Python)**:
      * **`Router`**: '일반 대화'인지 '명령어'인지 판단.
      * **`Recorder`**: 일반 대화는 DynamoDB에 저장.
      * **`Summarizer`**: 명령어 수신 시 DynamoDB 조회 후 Gemini API 호출.
3.  **Amazon DynamoDB**: 대화 로그를 저장하는 NoSQL 데이터베이스 (Partition Key: `chat_id` / Sort Key: `timestamp`)
4.  **Google Gemini API**: 대화 내용을 분석하고 요약문을 생성하는 LLM 엔진.


## 🛠 기술 스택 (Tech Stack)

- **Language**: Python 3.13
- **Framework**: AWS SAM (Serverless Application Model)
- **Infrastructure**: AWS Lambda, API Gateway, DynamoDB
- **AI Model**: 요약은 Google Gemini 3.8 Flash, 사진·음성·영상·자세히 읽기는 Gemini 3.5 Flash-Lite (빠르고 저렴)
- **Library**: `python-telegram-bot` (Async), `boto3`, `google-genai`, `httpx`


## 💡 핵심 기술 및 설계 (Key Engineering Patterns)

본 프로젝트는 안정적인 서비스 운영을 위해 다음과 같은 엔지니어링 패턴을 적용했습니다.

- **멱등성(Idempotency) 보장**:
    - 네트워크 지연이나 AI 처리 시간 초과로 인해 텔레그램 서버가 요청을 재전송(Retry)하는 경우, 중복 응답이 발생할 수 있습니다.
    - 이를 방지하기 위해 **DynamoDB의 조건부 쓰기(Conditional Write)** 를 활용하여, 이미 처리 중인 `update_id`가 들어오면 작업을 수행하지 않고 즉시 종료하는 로직을 구현했습니다.
- **비동기 파이프라인 최적화**:
    - AWS Lambda의 동기적 핸들러(Sync)와 Python 라이브러리의 비동기(Async) 특성을 효율적으로 연결하기 위해 `asyncio` 이벤트 루프 관리를 적용했습니다.
    - 봇 객체의 세션 수명 주기를 명확히 관리하여 `Event loop is closed`와 같은 런타임 오류를 방지했습니다.
- **메시지 수정 처리 (Logical Upsert)**:
    - 텔레그램은 메시지가 수정되면 `edited_message` 이벤트를 새로 보냅니다.
    - 기존 데이터를 DB에서 찾아 덮어쓰는(Physical Upsert) 방식은 DB 읽기/쓰기 비용이 듭니다.
    - 그래서 수정된 메시지도 새로운 행으로 저장(Append)하고, 요약 시 Python 메모리 상에서 **`msg_id`를 기준으로 중복을 제거(Deduplication)** 하여 가장 최신 내용만 반영하도록 구현했습니다.
```mermaid
sequenceDiagram
    participant T as Telegram
    participant L as Lambda
    participant D as DynamoDB
    participant G as Gemini

    Note over T, L: 메시지 수정 발생 (사과 -> 바나나)
    T->>L: Update (edited_message)
    L->>D: Insert New Row (Key: New Timestamp, Attr: msg_id=123)
    
    Note over T, L: 요약 요청 (/sum)
    T->>L: Request Summary
    L->>D: Query (Limit 100)
    D-->>L: Return [Msg(id=123, 사과), Msg(id=123, 바나나)]
    
    rect rgb(30, 30, 30)
        Note right of L: 🛠️ Python 내부 로직
        L->>L: Dict[msg_id] = Content
        L->>L: 덮어쓰기 수행 (사과 소멸, 바나나 유지)
    end
    
    L->>G: Optimized Prompt (XML)
    G-->>L: Structured Summary
    L->>T: Send Message
```


## 🚀 설치 및 배포 (Deployment)

이 프로젝트는 **AWS SAM CLI**를 사용하여 배포됩니다.

### 1. 사전 준비 (Prerequisites)

- AWS 계정 및 CLI 설정 (`aws configure`)
- SAM CLI, Python 3.13, Poetry 설치
- Telegram Bot Token 및 Google Gemini API Key 발급

### 2. 설치
```shell
git clone [repository-url]
cd telegram-summarizer-bot
poetry install
```

### 3. 배포
```shell
# 의존성 파일 생성
poetry export -f requirements.txt --output src/requirements.txt --without-hashes

# AWS SAM 빌드 및 배포
sam build
sam deploy --guided
```
_(배포 과정에서 API Key 등을 입력받습니다.)_

### 4. 웹훅 연결 (Webhook Setup)
배포가 완료되면 Outputs에 출력된 URL을 사용하여 텔레그램과 봇을 연결해야 합니다.

봇은 텔레그램이 보낸 요청만 받습니다. 웹훅의 비밀 토큰(`secret_token`)은 봇 토큰에서 계산한 값이어야 하며, 다른 요청은 403으로 거절합니다.

```shell
# [TOKEN]과 [API_GATEWAY_URL]을 본인의 것으로 변경하여 터미널에서 실행.
# 주의: []는 제외하고 입력.
SECRET=$(python -c "import hmac,hashlib;print(hmac.new(b'[TOKEN]',b'telegram-webhook-secret',hashlib.sha256).hexdigest())")
curl -X POST "https://api.telegram.org/bot[TOKEN]/setWebhook" -d "url=[API_GATEWAY_URL]" -d "secret_token=$SECRET" -d "drop_pending_updates=true"
```

단톡방의 보통 글까지 받으려면 BotFather에서 `/setprivacy`를 Disable로 바꿉니다. 이미 들어가 있던 방에서는 봇을 뺐다가 다시 넣어야 적용됩니다.

### 5. 설정 페이지 연결 (Mini App)
BotFather에서 `/newapp`으로 봇에 미니앱을 만들고, Web App URL은 API 주소의 `/bot`을 `/settings`로 바꾼 값, 짧은 이름은 `settings`(`ChatConfig.MINIAPP_SHORT_NAME`)로 정합니다. 단톡방에서 `/settings`를 치면 24시간 유효한 링크 버튼이 오고, 페이지는 텔레그램 서명(initData)과 방 토큰, 관리자 여부를 확인합니다.

### 6. 실패 알림 받기 (선택)
Gemini 크레딧이 떨어지거나 요약이 실패하면 봇 주인의 1:1 방으로 알립니다. 같은 문제는 1시간에 한 번만 알립니다. 아래 명령이 만든 링크를 열어 '시작'을 누르면 그 방이 등록됩니다. 주인을 등록하면 요약 봇도 주인과 주인이 허락한 사람만 방에 넣을 수 있고, 다른 사람이 넣으면 스스로 나갑니다. 이미 들어가 있는 방은 그대로입니다. 링크의 암호는 봇 토큰에서 계산하므로 남에게 보내지 않습니다.

```shell
python -c "import hmac,hashlib;print('https://t.me/[BOT_NAME]?start='+hmac.new(b'[TOKEN]',b'owner-alert',hashlib.sha256).hexdigest()[:32])"
```

### 7. 대화 봇 붙이기 (선택)
1. BotFather에서 `/newbot`으로 봇을 하나 더 만들고, `/setprivacy`를 Disable로 바꿉니다.
2. PowerShell 7에서 아래를 실행하고 그 봇의 토큰을 넣습니다. 토큰은 화면에 보이지 않고 AWS에만 저장됩니다.
```powershell
./scripts/connect_talk_bot.ps1
```
3. 요약 봇이 있는 방에 대화 봇을 넣습니다. 6번에서 등록한 주인과 주인이 허락한 사람만 넣을 수 있고, 다른 사람이 넣으면 봇이 스스로 나갑니다.
4. 다른 사람도 넣게 하려면 주인이 대화 봇과의 1:1 방에서 `/invite`를 치고 [사람 고르기]로 고릅니다. 같은 화면에서 뺄 수 있습니다. 이 명단은 요약 봇에도 적용됩니다.

페르소나를 더하려면 `TALKER_GUIDE.md`를 따라 `src/talker.py`에 붙이고 `python src/talker.py`로 확인합니다. 끼어드는 기준은 `src/settings.py`의 `TalkConfig.JOIN_MODES`에 있습니다.

***

## 🎭 말투(페르소나) 추가
말투는 `src/personas.py` 한 파일에 모여 있습니다. 한 묶음을 더하면 설정 페이지의 단추까지 생깁니다. 쓰는 법은 [PERSONA_GUIDE.md](PERSONA_GUIDE.md)에 있으며, 그대로 다른 AI에게 붙여 넣어도 됩니다. 추가한 뒤에는 확인하고 배포합니다.

```shell
python src/personas.py
```

***

## 📅 로드맵 (Roadmap)
- [x] v1.0: 기본 요약 기능 및 DB 연동 완료
- [x] v1.1.0: 마이너 리팩토링(저장과 요약에서의 중복 방지 로직 추가, ai 프롬프트 방식 개선)
- [x] v1.1.1: 시스템 프롬프트 개선 및 마이너 업데이트(명령어 수정, 에러 메시지 개선)
- [x] v1.1.2: 요약 전송 시 HTML 이스케이프 버그 수정, Lambda 런타임 Python 3.13
- [x] v1.2.0: 요약 형식 개편(한 줄 + 접힌 상세), Gemini 3.5 Flash-Lite, google-genai SDK로 이전
- [x] v1.3.0: 다시 요약 버튼(이슈 #2), 미디어 표식·캡션 저장, `/summary` 별칭, `/about` 안내 수정
- [x] v1.4.0: 링크 제목·설명을 요약 맥락에 포함 (SSRF 방어 포함)
- [x] v1.5.0: 사진·음성 내용 읽기, 유튜브 영상 미리 요약(비동기 작업 함수 + DynamoDB 캐시)
- [x] v1.6.0: 요약 상세를 시간순(최근이 아래)으로, 사진·음성도 올라올 때 미리 처리해 저장
- [x] v1.6.1: 프롬프트의 시각 지시 충돌 정리(상세 줄 앞 시각 태그만 예외)
- [x] v1.6.2: 사진 설명에서 노출 정도를 완곡하게 바꾸지 않음, 모델 판정 로그
- [x] v1.7.0: 웹훅 비밀 토큰 검사(위조 업데이트 거절)
- [x] v1.8.0: 답장 /sum(그 지점부터 요약 · 링크/사진/음성 상세), 보낸 사람 번호 저장
- [x] v1.9.0: 방별 설정 페이지(텔레그램 미니앱, 관리자만), 내 메시지 제외(/optout·/optin)
- [x] v1.10.0: 요약 모델을 Gemini 3.8 Flash로(사진·영상은 그대로), 말투 설정이 지켜지게 수정, 전달한 글의 원래 쓴 사람과 답장한 글을 모델에 알림, 제외한 사람의 글은 전달하거나 답장으로 불러도 읽지 않음, 실패를 우리말로 알리고 기록, 크레딧이 떨어지거나 요약이 실패하면 봇 주인의 1:1 방으로 알림, 설정 화면 안내 수정
- [x] v1.11.0: 말투를 `personas.py` 한 파일로 모으고 설정 페이지 단추를 거기서 만듦, 쓰는 법(PERSONA_GUIDE.md)과 확인 도구, 메스가키 말투 추가
- [x] v1.12.0: 요약 봇이 대화에도 참여 (v1.13.0에서 대화 봇으로 나눔)
- [x] v1.13.0: 대화 봇을 따로 둠(요약 봇은 요약만). 도구를 스스로 쓰는 에이전트, 고칠 수 있는 장기 기억, 방마다 페르소나와 답변 스타일
- [x] v1.13.1: 대화 봇에게 한 말은 방의 결정이나 약속일 때만 요약에 넣음, 유튜브 영상을 볼 때 자세한 메모도 저장해 대화 봇이 읽음
- [x] v1.14.0: 대화 봇이 더 많은 것을 기억하고, 새벽마다 방 일기를 적음
- [x] v1.15.0: 대화 봇이 이모지로 반응하고, 지난 글을 찾아 답장으로 데려가고, 투표를 올리고 닫음. 대화 원문을 30일 보관
- [x] v1.16.0: 대화 봇이 약속 알림과 참석 버튼, 챙길 것 목록을 맡음. 나만 보이는 `/memory`, 답을 더하고 결과를 숨기는 투표
- [x] v1.17.0: 봇 주인이 `/invite`로 두 봇을 방에 넣을 수 있는 사람을 관리
- [x] v1.18.0: 대화 봇이 방에서 나갈 때 기억이 지워지지 않던 문제를 고치고, 부르지 않은 질문에도 검색해서 답함
- [x] v1.19.0: 대화 봇이 정기 작업을 맡음, 답이 나온 검색을 되풀이하지 않음, 쓴 토큰 수를 기록
