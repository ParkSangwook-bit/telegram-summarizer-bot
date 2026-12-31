"""
대화 봇이 맡는 약속, 알림, 챙길 것 목록.

부탁받으면 방에 약속 글(카드)을 올리고, 버튼으로 온 답을 그 글에 바로 고쳐 적고, 시간 전에 알린다.
- 약속은 TALK_PLANS 파티션에 하나씩 둔다. 정렬 키는 약속 번호. 사람의 답은 p_사람번호, 챙길 것은 d_순서 칸에 따로 적어, 여럿이 한꺼번에 눌러도 서로 지우지 않는다.
- 시각은 EventBridge Scheduler가 맞춘다. 예약에는 약속 번호와 시각만 넣고, 울릴 때 약속을 다시 읽는다.
  그래서 시각을 바꾸거나 취소하면 옛 예약은 울려도 아무 일도 하지 않는다. 울린 예약은 스스로 지워진다.
"""
import asyncio
import html
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

import boto3
import telegram
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import app
import memory
from settings import KEEP_DAYS, PlanConfig

KST = timezone(timedelta(hours=9))
PARTITION = memory.PLANS_PARTITION
esc = lambda s: html.escape(s, quote=False)

class Refused(Exception):
    """ 모델에게 그대로 돌려줄 거절 까닭 """

# ===============================================================
# 읽기
# ===============================================================

def get(plan_id):
    return app.table.get_item(Key={'chat_id': PARTITION, 'timestamp': str(plan_id)}, ConsistentRead=True).get('Item')

def current(chat_id):
    """ 이 방의 다가오는 약속과 날짜 없는 목록 (가까운 것부터, 날짜 없는 것은 뒤에) """
    just_now = (datetime.now(KST) - timedelta(hours=PlanConfig.SHOWN_AFTER_HOURS)).isoformat()
    return sorted((r for r in memory.posted(PARTITION, chat_id) if r['is_open'] and (not r['at'] or r['at'] > just_now)), key=lambda r: r['at'] or "9" + r['made_at'])

def answers(row, going):
    """ 갈지 답한 사람들 [(번호, 이름)] """
    return [(key[2:], a['name']) for key, a in sorted(row.items()) if key.startswith("p_") and a and a['going'] == going]

def items(row):
    """ 챙길 것 [(순서, 이름, 끝낸 사람)]. 뺀 것은 빈칸으로 남겨 순서가 밀리지 않게 함 """
    return [(i, name, row.get(f"d_{i}")) for i, name in enumerate(row['items']) if name]

def when_text(at, now=None):
    t, now = datetime.fromisoformat(at), now or datetime.now(KST)
    year = f"{t.year}년 " if t.year != now.year and t - now > timedelta(days=90) else ""
    return f"{year}{t.month}월 {t.day}일 ({'월화수목금토일'[t.weekday()]}) {'오전' if t.hour < 12 else '오후'} {t.hour % 12 or 12}:{t:%M}"

def before_text(minutes):
    """ 몇 분 전인지 """
    days, hours, rest = minutes // 1440, minutes % 1440 // 60, minutes % 60
    return " ".join(f"{n}{unit}" for n, unit in ((days, "일"), (hours, "시간"), (rest, "분")) if n) + " 전" if minutes else "제시간"

def as_xml(chat_id):
    """ 모델에게 보일 약속들 """
    lines = []
    for r in current(chat_id)[:PlanConfig.SHOWN]:
        when = f'{r["at"][:10]} ({"월화수목금토일"[datetime.fromisoformat(r["at"]).weekday()]}) {r["at"][11:16]}' if r['at'] else ""
        names = lambda going: html.escape(", ".join(name for _, name in answers(r, going)))
        who = f' going="{names(True)}" not_going="{names(False)}"' if r['gather'] else ""
        remind = ", ".join(before_text(int(m)) for m in r['remind']) if r['at'] else ""
        things = "".join(f'<item done_by="{html.escape(done["name"]) if done else ""}">{html.escape(name)}</item>' for _, name, done in items(r))
        lines.append(f'<plan id="{r["timestamp"]}" n="{r["card"]}" when="{when}" place="{html.escape(r["place"])}" remind="{remind}"{who}>{html.escape(r["title"])}{things}</plan>\n')
    return "\n<plans>\n" + "".join(lines) + "</plans>" if lines else ""

# ===============================================================
# 방에 올린 약속 글
# ===============================================================

def card(row):
    """ 약속 글과 버튼 """
    lines = [f"{'📅' if row['at'] else '📝'} <b>{esc(row['title'])}</b>"]
    if row['at']:
        lines.append(when_text(row['at']))
    if row['place']:
        lines.append(f"📍 {esc(row['place'])}")
    if not row['is_open']:
        return "\n".join([f"<s>{line}</s>" for line in lines] + ["취소했습니다."]), None
    if row['at']:
        lines.append(f"🔔 {', '.join(before_text(int(m)) for m in row['remind'])}에 알립니다")
    buttons, yes, no = [], answers(row, True), answers(row, False)
    if row['gather']:
        lines += [""] + [f"{label} {len(who)}명" + (": " + esc(", ".join(name for _, name in who)) if who else "") for label, who in (("감", yes), ("못 감", no))]
        buttons.append([InlineKeyboardButton("감", callback_data=f"plan|{row['timestamp']}|yes"), InlineKeyboardButton("못 감", callback_data=f"plan|{row['timestamp']}|no")])
    things = items(row)
    if things:
        lines += [""] + [f"{'✅' if done else '⬜'} {esc(name)}" + (f" ({esc(done['name'])})" if done else "") for _, name, done in things]
        each = [InlineKeyboardButton(f"{'✅' if done else '⬜'} {app.clip(name, 24)}", callback_data=f"plan|{row['timestamp']}|{i}") for i, name, done in things]
        buttons += [each[i:i + 2] for i in range(0, len(each), 2)]
    return "\n".join(lines), InlineKeyboardMarkup(buttons) if buttons else None

async def redraw(bot, plan_id):
    """ 약속 글을 지금 값으로 고침. 고치는 사이에 다른 답이 왔으면 한 번 더 """
    row = get(plan_id)
    for _ in range(3):
        if not row or not row['card']:
            return
        text, buttons = card(row)
        try:
            await bot.edit_message_text(chat_id=int(row['room']), message_id=int(row['card']), text=text, parse_mode='HTML', reply_markup=buttons, disable_web_page_preview=True)
        except telegram.error.TelegramError as e:  # 그대로이거나, 글이 지워졌거나, 너무 자주 고침. 적은 것은 그대로 남음
            if "not modified" not in str(e):
                print(f"Plan Card Error: {type(e).__name__}: {e}")
        newest = get(plan_id)
        if newest == row:
            return
        row = newest

def redraw_now(plan_id):
    """ 작업 함수에서 약속 글을 고침 """
    import talk
    async def go():
        async with app.QuietBot(token=talk.token()) as bot:
            await redraw(bot, plan_id)
    asyncio.run(go())

async def press(bot, query, plan_id, what):
    """ 약속 글의 버튼을 누름. 누른 사람의 답으로만 적음 """
    row, chat = get(plan_id), query.message.chat.id if query.message else None
    tell = lambda text: bot.answer_callback_query(callback_query_id=query.id, text=text)
    if not row or row['room'] != str(chat) or not row['is_open']:
        await tell("취소했거나 끝난 약속입니다.")
        return
    if what in ("yes", "no"):
        if row['at'] and row['at'] <= memory.now():
            await tell("이미 지난 약속입니다.")
            return
        done, said = answer(row, query.from_user, what == "yes"), f"'{'감' if what == 'yes' else '못 감'}'으로 적었습니다."
    else:
        i = int(what)
        if i >= len(row['items']) or not row['items'][i]:
            await tell("목록에서 뺀 것입니다.")
            return
        finished = not row.get(f"d_{i}")
        done, said = save(plan_id, **{f"d_{i}": {'id': str(query.from_user.id), 'name': query.from_user.first_name} if finished else None}), f"{'✅' if finished else '⬜'} {app.clip(row['items'][i], 60)}"
    await tell(said if done else "취소했거나 끝난 약속입니다.")
    if done:
        await redraw(bot, plan_id)

# ===============================================================
# 적고 고치기
# ===============================================================

def save(plan_id, **values):
    """ 약속을 고침. 그사이 취소했으면 False """
    return memory.change_row(PARTITION, plan_id, Attr('is_open').eq(True), **values)

def answer(row, user, going):
    return save(row['timestamp'], **{f"p_{user.id}": {'name': user.first_name, 'going': going}})

def parse_when(text, weekday=""):
    """ 모델이 적은 시각을 확인함. 요일을 함께 받아, 날짜 셈이 틀렸으면 거절함 """
    try:
        t = datetime.strptime(memory.same(str(text)).replace("T", " ")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    except ValueError:
        raise Refused("when must be YYYY-MM-DD HH:MM. If they did not say the hour, ask them")
    real = "월화수목금토일"[t.weekday()]
    if weekday and str(weekday).strip()[:1] != real:
        raise Refused(f"{t:%Y-%m-%d} is {real}요일, not {weekday}. Work out the date again")
    now = datetime.now(KST)
    if t <= now + timedelta(minutes=1):
        raise Refused(f"that time has already passed. It is now {now:%Y-%m-%d %H:%M}")
    if t > now + timedelta(days=PlanConfig.MAX_DAYS):
        raise Refused("too far away, one year at most")
    return t.isoformat()

def pick_reminders(at, wanted, gather):
    """ (알릴 때들, 이미 지나서 뺀 것들). 몇 분 전인지로 적음. 남는 것이 없으면 제시간에 알림 """
    asked = sorted({max(0, min(int(m), PlanConfig.MAX_DAYS * 1440)) for m in wanted or []}, reverse=True)[:PlanConfig.REMINDERS] or [PlanConfig.REMIND_MINUTES if gather else 0]
    left = (datetime.fromisoformat(at) - datetime.now(KST)).total_seconds() / 60
    fits = [m for m in asked if m < left - 1]
    return fits or [0], [m for m in asked if m not in fits]

def clean_items(names):
    return list(dict.fromkeys(app.clip(memory.same(str(n)), PlanConfig.ITEM_LENGTH) for n in names or [] if memory.same(str(n))))

def expires(at):
    """ 약속이 지나고 대화 원문만큼 더 둔 뒤 지움 """
    return int((datetime.fromisoformat(at) if at else datetime.now(KST)).timestamp()) + KEEP_DAYS * 24 * 60 * 60

def make(chat_id, by, title, when="", weekday="", place="", remind_minutes=None, gather=False, item_names=None):
    """ 약속을 적고 방에 올림. 예약을 먼저 걸어, 알리지 못할 약속은 올리지 않음 """
    title, at, things = app.clip(memory.same(title), PlanConfig.TITLE_LENGTH), parse_when(when, weekday) if when else "", clean_items(item_names)
    if not title or not (at or things):
        raise Refused("it needs a title, and a time or a list of items")
    if len(things) > PlanConfig.ITEMS:
        raise Refused(f"at most {PlanConfig.ITEMS} items")
    if len(current(chat_id)) >= PlanConfig.LIMIT:
        raise Refused("this room already has too many plans. Ask which one to cancel")
    remind, late = pick_reminders(at, remind_minutes, gather) if at else ([], [])
    row = {'chat_id': PARTITION, 'timestamp': secrets.token_hex(4), 'message_id': 0, 'room': str(chat_id), 'title': title, 'at': at, 'place': app.clip(memory.same(place), PlanConfig.TITLE_LENGTH),
           'remind': remind, 'gather': bool(gather), 'items': things, 'is_open': True, 'card': 0, 'made_by': int(by), 'made_at': memory.now(), 'ttl': expires(at)}
    schedule(row)
    app.table.put_item(Item=row)
    try:
        text, buttons = card(row)
        sent = app.run_with_retry(lambda: post(chat_id, text, buttons), sending=True)
    except Exception:
        app.table.delete_item(Key={'chat_id': PARTITION, 'timestamp': row['timestamp']})
        raise
    save(row['timestamp'], card=sent.message_id)
    return {**row, 'card': sent.message_id}, late

def change(chat_id, plan_id, title="", when="", weekday="", place="", remind_minutes=None, add_items=None, drop_items=None):
    """ 약속을 고침. 비워 둔 것은 그대로 둠 """
    row, new, late = find(chat_id, plan_id), {}, []
    if memory.same(title):
        new['title'] = app.clip(memory.same(title), PlanConfig.TITLE_LENGTH)
    if memory.same(place):
        new['place'] = app.clip(memory.same(place), PlanConfig.TITLE_LENGTH)
    if when:
        new['at'] = parse_when(when, weekday)
        new['ttl'] = expires(new['at'])
    at = new.get('at') or row['at']
    if at and (when or remind_minutes is not None):
        new['remind'], late = pick_reminders(at, remind_minutes if remind_minutes is not None else [int(m) for m in row['remind']], row['gather'])
    dropped, known = {n.lower() for n in clean_items(drop_items)}, {n.lower() for n in row['items'] if n}
    if dropped - known:
        raise Refused(f"not in that list: {', '.join(sorted(dropped - known))}")
    if dropped or add_items:
        kept = ["" if name.lower() in dropped else name for name in row['items']]
        new['items'] = kept + [n for n in clean_items(add_items) if n not in kept]
        if len([n for n in new['items'] if n]) > PlanConfig.ITEMS or len(new['items']) > PlanConfig.ITEMS * 3:
            raise Refused(f"at most {PlanConfig.ITEMS} items")
    if not new:
        raise Refused("nothing to change")
    row = {**row, **new}
    if 'remind' in new:
        schedule(row)
    if not save(plan_id, **new):
        raise Refused("that plan was just cancelled")
    redraw_now(plan_id)
    return row, late

def cancel(chat_id, plan_id):
    row = find(chat_id, plan_id)
    save(plan_id, is_open=False)
    redraw_now(plan_id)
    return row

def find(chat_id, plan_id):
    row = next((r for r in current(chat_id) if r['timestamp'] == str(plan_id)), None)
    if not row:
        raise Refused("no such plan in <plans>")
    return row

def leave(chat_id, user_id):
    """ 방에서 나갔거나 제외를 켠 사람의 답을 약속에서 뺌 """
    for r in memory.posted(PARTITION, chat_id):
        mine = [k for k, v in r.items() if v and (k == f"p_{user_id}" or k.startswith("d_") and v['id'] == str(user_id))]
        if mine:
            memory.change_row(PARTITION, r['timestamp'], Attr('chat_id').exists(), **{k: None for k in mine})

# ===============================================================
# 알리기
# ===============================================================

async def post(chat_id, text, buttons=None, reply_to=None):
    import talk
    async with app.QuietBot(token=talk.token()) as bot:
        return await bot.send_message(chat_id=int(chat_id), text=text, parse_mode='HTML', reply_markup=buttons, disable_web_page_preview=True,
                                      reply_parameters=telegram.ReplyParameters(message_id=reply_to, allow_sending_without_reply=True) if reply_to else None)

_scheduler = None

def schedule(row):
    """ 알릴 때마다 예약을 하나씩 걺. 이름에 약속 시각을 넣어, 같은 예약을 두 번 걸지 않음 """
    if not row['at'] or not row['remind']:
        return
    at = datetime.fromisoformat(row['at'])
    for minutes in map(int, row['remind']):
        book(f"{row['timestamp']}-{at:%Y%m%d%H%M}-{minutes}", at - timedelta(minutes=minutes), {'task': 'remind', 'plan': row['timestamp'], 'at': row['at'], 'minutes': minutes})

def book(name, at, event):
    """ 그 시각(한국)에 작업 함수가 event를 받게 예약함. 같은 이름의 예약이 이미 있으면 그대로 둠 """
    global _scheduler
    _scheduler = _scheduler or boto3.client('scheduler')
    role = os.environ["REMINDER_ROLE_ARN"]
    me = f"arn:aws:lambda:{os.environ['AWS_REGION']}:{role.split(':')[4]}:function:{os.environ['AWS_LAMBDA_FUNCTION_NAME']}"
    try:
        _scheduler.create_schedule(
            GroupName=os.environ["REMINDER_GROUP"], Name=name, ScheduleExpression=f"at({at:%Y-%m-%dT%H:%M:%S})", ScheduleExpressionTimezone="Asia/Seoul",
            FlexibleTimeWindow={'Mode': 'OFF'}, ActionAfterCompletion='DELETE',
            Target={'Arn': me, 'RoleArn': role, 'Input': json.dumps(event), 'RetryPolicy': {'MaximumEventAgeInSeconds': 900, 'MaximumRetryAttempts': 10}})
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConflictException':
            raise

def left_text(at, now=None):
    """ 약속까지 남은 시간 """
    t, now = datetime.fromisoformat(at), now or datetime.now(KST)
    minutes = round((t - now).total_seconds() / 60)
    if minutes < 1:
        return "지금입니다."
    if minutes < 60:
        return f"{minutes}분 뒤입니다."
    if minutes < 12 * 60:
        return f"{minutes // 60}시간{f' {minutes % 60}분' if minutes % 60 else ''} 뒤입니다."
    days = (t.date() - now.date()).days
    return ("오늘입니다." if not days else "내일입니다." if days == 1 else f"{days}일 뒤입니다.")

def remind(event):
    """ 작업 함수 진입점: 예약한 때가 됨. 약속을 다시 읽어, 그대로일 때만 알림. 올 사람을 부르고 아직 안 챙긴 것을 보임 """
    import talk
    row, minutes = get(event['plan']), int(event['minutes'])
    if not talk.token() or not row or not row['is_open'] or row['at'] != event['at'] or minutes not in map(int, row['remind']):
        return {'status': 'skipped'}
    if app.is_duplicate_request(f"remind:{event['plan']}:{event['at']}:{minutes}"):
        return {'status': 'skipped'}
    lines = [f"🔔 <b>{esc(row['title'])}</b> · {left_text(row['at'])}", when_text(row['at']) + (f" · 📍 {esc(row['place'])}" if row['place'] else "")]
    people = [f'<a href="tg://user?id={uid}">{esc(name)}</a>' for uid, name in answers(row, True)]
    left = [esc(name) for _, name, done in items(row) if not done]
    lines += [" ".join(people)] if people else []
    lines += ["아직 남은 것: " + ", ".join(left)] if left else []
    try:
        app.run_with_retry(lambda: post(row['room'], "\n".join(lines), reply_to=int(row['card'])), sending=True)
    except Exception as e:
        print(f"Remind Error: {type(e).__name__}: {e}")
        return {'status': 'failed'}
    return {'status': 'done'}
