"""
대화 봇이 맡는 정기 작업: 매일, 매주, 매달 정한 때에 부탁받은 일을 스스로 한다.

- 작업은 TALK_JOBS 파티션에 하나씩 둔다. 정렬 키는 작업 번호. 그만두면 줄을 지운다.
- 예약은 늘 다음 한 번만 건다(EventBridge Scheduler). 울리면 다음 때를 먼저 적고 예약한 뒤에 일을 하므로, 일이 실패해도 다음 때는 온다.
  예약에는 작업 번호와 시각만 있고 울릴 때 다시 읽으므로, 그만뒀거나 시각을 바꾼 작업의 옛 예약은 아무 일도 하지 않는다.
- 끊긴 예약은 새벽 5시에 이어 붙인다(mend).
- 고치고 그만두게 하는 것은 맡긴 사람과 방 관리자만 할 수 있다. 맡긴 사람이 방을 나가거나 제외를 켜면 그 작업도 지운다.
"""
import asyncio
import calendar
import html
import re
import secrets
from datetime import datetime, timedelta

import telegram
from boto3.dynamodb.conditions import Attr, Key
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import app
import memory
import plans
from plans import KST, Refused, esc
from settings import JobConfig

PARTITION = memory.JOBS_PARTITION
DAYS = "월화수목금토일"

def get(job_id):
    return app.table.get_item(Key={'chat_id': PARTITION, 'timestamp': str(job_id)}, ConsistentRead=True).get('Item')

def current(chat_id):
    """ 이 방의 정기 작업 (먼저 맡긴 것부터) """
    return memory.posted(PARTITION, chat_id)

def find(chat_id, job_id):
    row = next((r for r in current(chat_id) if r['timestamp'] == str(job_id)), None)
    if not row:
        raise Refused("no such job in <jobs>")
    return row

# ===============================================================
# 때
# ===============================================================

def next_time(row, after=None):
    """ after 뒤로 처음 오는 때. 그 달에 없는 날(31일)은 그 달의 마지막 날로 봄 """
    after = after or datetime.now(KST)
    hour, minute = map(int, row['time'].split(":"))
    for i in range(63):
        t = (after + timedelta(days=i)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        fits = {'day': True, 'week': DAYS[t.weekday()] in row['weekdays'], 'month': t.day == min(int(row['day']), calendar.monthrange(t.year, t.month)[1])}[row['every']]
        if fits and t > after:
            return t.isoformat()

def every_text(row):
    """ '매주 월·수요일 오전 9:00' """
    hour, minute = map(int, row['time'].split(":"))
    days = {'day': "매일", 'week': f"매주 {'·'.join(row['weekdays'])}요일", 'month': f"매달 {int(row['day'])}일"}[row['every']]
    return f"{days} {'오전' if hour < 12 else '오후'} {hour % 12 or 12}:{minute:02}"

def clean_when(every, weekdays, day, at):
    """ 모델이 적은 때를 확인함 """
    if every not in ('day', 'week', 'month'):
        raise Refused("every must be day, week or month. Once a day is the most often, and every other week is not possible")
    if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", str(at or "").strip()):
        raise Refused("time must be HH:MM. If they did not say the hour, ask them")
    named = {str(d).strip()[:1] for d in weekdays or []}
    if every == 'week' and (not named or named - set(DAYS)):
        raise Refused("a weekly job needs weekdays such as 월. If they did not say which day, ask them")
    if every == 'month' and not 1 <= int(day or 0) <= 31:
        raise Refused("a monthly job needs day, 1 to 31. If they did not say which day, ask them")
    return {'every': every, 'weekdays': [d for d in DAYS if d in named] if every == 'week' else [], 'day': int(day) if every == 'month' else 0, 'time': str(at).strip().zfill(5)}

def book(row):
    plans.book(f"job-{row['timestamp']}-{datetime.fromisoformat(row['next_at']):%Y%m%d%H%M}", datetime.fromisoformat(row['next_at']), {'task': 'job', 'job': row['timestamp'], 'at': row['next_at']})

# ===============================================================
# 방에 올린 글과 버튼
# ===============================================================

def as_xml(chat_id):
    """ 모델에게 보일 정기 작업들 """
    lines = [f'<job id="{r["timestamp"]}" when="{every_text(r)}" next="{r["next_at"][:16]}" by="{html.escape(r["made_name"])}">{html.escape(r["task"])}</job>\n' for r in current(chat_id)]
    return "\n<jobs>\n" + "".join(lines) + "</jobs>" if lines else ""

def card(row, stopped=False):
    lines = [f"🔁 <b>{every_text(row)}</b>", esc(row['task'])]
    if stopped:
        return "\n".join([f"<s>{line}</s>" for line in lines] + ["그만했습니다."]), None
    return "\n".join(lines + ["", f"다음: {plans.when_text(row['next_at'])}", f"{esc(row['made_name'])}님이 맡겼습니다."]), InlineKeyboardMarkup([[InlineKeyboardButton("그만하기", callback_data=f"job|{row['timestamp']}")]])

async def redraw(bot, row, stopped=False):
    if not row['card']:
        return
    text, buttons = card(row, stopped)
    try:
        await bot.edit_message_text(chat_id=int(row['room']), message_id=int(row['card']), text=text, parse_mode='HTML', reply_markup=buttons, disable_web_page_preview=True)
    except telegram.error.TelegramError as e:  # 그대로이거나 지워진 글
        if "not modified" not in str(e):
            print(f"Job Card Error: {type(e).__name__}: {e}")

async def may_change(bot, row, user_id):
    """ 맡긴 사람이거나 방 관리자인지 """
    return int(row['made_by']) == int(user_id) or (await bot.get_chat_member(int(row['room']), int(user_id))).status in ('creator', 'administrator')

async def press(bot, query, job_id):
    """ [그만하기] 버튼 """
    row, chat = get(job_id), query.message.chat.id if query.message else None
    tell = lambda text: bot.answer_callback_query(callback_query_id=query.id, text=text)
    if not row or row['room'] != str(chat):
        await tell("이미 그만둔 작업입니다.")
    elif not await may_change(bot, row, query.from_user.id):
        await tell("맡긴 사람과 방 관리자만 그만두게 할 수 있습니다.")
    else:
        erase(row)
        await tell("그만했습니다.")
        await redraw(bot, row, stopped=True)

def erase(row):
    app.table.delete_item(Key={'chat_id': PARTITION, 'timestamp': row['timestamp']})

def with_bot(go):
    """ 작업 함수에서 봇으로 할 일을 함 """
    import talk
    async def run():
        async with app.QuietBot(token=talk.token()) as bot:
            return await go(bot)
    return asyncio.run(run())

# ===============================================================
# 맡기고 고치기
# ===============================================================

def make(chat_id, by, name, task, every, weekdays=None, day=None, at=""):
    """ 작업을 적고 방에 올림. 예약을 먼저 걸어, 하지 못할 작업은 올리지 않음 """
    task = app.clip(memory.same(task), JobConfig.TASK_LENGTH)
    if not task:
        raise Refused("say what to do each time")
    if len(current(chat_id)) >= JobConfig.LIMIT:
        raise Refused(f"this room already has {JobConfig.LIMIT} jobs, the most it can have. Ask which one to stop")
    row = {'chat_id': PARTITION, 'timestamp': secrets.token_hex(4), 'message_id': 0, 'room': str(chat_id), 'task': task, **clean_when(every, weekdays, day, at),
           'card': 0, 'made_by': int(by), 'made_name': name, 'made_at': memory.now()}
    row['next_at'] = next_time(row)
    book(row)
    app.table.put_item(Item=row)
    try:
        text, buttons = card(row)
        sent = app.run_with_retry(lambda: plans.post(chat_id, text, buttons), sending=True)
    except Exception:
        erase(row)
        raise
    memory.change_row(PARTITION, row['timestamp'], Attr('room').exists(), card=sent.message_id)
    return {**row, 'card': sent.message_id}

def change(chat_id, by, job_id, task="", every="", weekdays=None, day=None, at=""):
    """ 작업을 고침. 비워 둔 것은 그대로 둠 """
    row = find(chat_id, job_id)
    if not with_bot(lambda bot: may_change(bot, row, by)):
        raise Refused(f"only {row['made_name']}, who set it, and the room's admins can change it. Nothing was changed")
    new = {'task': app.clip(memory.same(task), JobConfig.TASK_LENGTH) or row['task'], **clean_when(every or row['every'], weekdays or row['weekdays'], day or row['day'], at or row['time'])}
    if all(row[k] == v for k, v in new.items()):
        raise Refused("nothing to change")
    row = {**row, **new}
    row['next_at'] = new['next_at'] = next_time(row)
    book(row)
    if not memory.change_row(PARTITION, job_id, Attr('room').exists(), **new):
        raise Refused("that job was just stopped")
    with_bot(lambda bot: redraw(bot, row))
    return row

def stop(chat_id, by, job_id):
    row = find(chat_id, job_id)
    if not with_bot(lambda bot: may_change(bot, row, by)):
        raise Refused(f"only {row['made_name']}, who set it, and the room's admins can stop it. It is still on")
    erase(row)
    with_bot(lambda bot: redraw(bot, row, stopped=True))
    return row

def leave(chat_id, user_id):
    """ 방에서 나갔거나 제외를 켠 사람이 맡긴 작업을 지움 """
    for r in current(chat_id):
        if int(r['made_by']) == int(user_id):
            erase(r)

# ===============================================================
# 때가 됨
# ===============================================================

def run(event):
    """ 작업 함수 진입점: 예약한 때가 됨. 다음 때를 적은 쪽만 일을 하므로, 같은 예약이 두 번 울려도 한 번만 함 """
    import talk
    row = get(event['job'])
    if not talk.token() or not row or row['next_at'] != event['at']:
        return {'status': 'skipped'}
    following = next_time(row, max(datetime.now(KST), datetime.fromisoformat(row['next_at'])))
    if not memory.change_row(PARTITION, row['timestamp'], Attr('next_at').eq(event['at']), next_at=following):
        return {'status': 'skipped'}
    try:
        book({**row, 'next_at': following})
    except Exception as e:  # 새벽 5시에 이어 붙임
        print(f"Job Book Error: {type(e).__name__}: {e}")
    return talk.do_job(row)

def mend():
    """ 새벽 5시: 끊긴 예약을 이어 붙임. 이미 걸린 예약은 그대로 둠. 놓친 때의 일은 하지 않고 다음 때로 넘어감 """
    now, start, rows = datetime.now(KST), None, []
    while True:
        page = app.table.query(KeyConditionExpression=Key('chat_id').eq(PARTITION), **({'ExclusiveStartKey': start} if start else {}))
        rows, start = rows + page.get('Items', []), page.get('LastEvaluatedKey')
        if not start:
            break
    for row in rows:
        try:
            if datetime.fromisoformat(row['next_at']) < now - timedelta(minutes=20):  # 방금 울린 것은 아직 하는 중일 수 있음
                following = next_time(row, now)
                if not memory.change_row(PARTITION, row['timestamp'], Attr('next_at').eq(row['next_at']), next_at=following):
                    continue
                row = {**row, 'next_at': following}
            if datetime.fromisoformat(row['next_at']) > now:
                book(row)
        except Exception as e:
            print(f"Job Mend Error: {type(e).__name__}: {e}")
