"""
대화 봇: 이 방의 전속 에이전트. 부르면 대답하고, 부탁받은 일(검색, 링크·파일 읽기, 기억하기)을 한다. 부르지 않으면 조용하다.
페르소나는 talker.py, 장기 기억은 memory.py, 약속과 알림은 plans.py, 정기 작업은 jobs.py, 방에 넣을 수 있는 사람은 inviters.py.

요약 봇과는 이렇게 이어진다. (텔레그램에서 봇은 다른 봇의 글을 볼 수 없어, 둘 사이의 일은 모두 서버 안에서 함)
- 대화 원문은 요약 봇이 저장하고(30일), 이 봇은 그것을 단기 기억으로 그대로 읽는다. 그래서 두 봇이 같은 방에 있어야 한다. 제외(/optout)도 함께 지킨다.
- 이 봇이 한 말과 요약 봇이 올린 요약도 원문에 남긴다. 이 봇만 읽고, 요약에는 넣지 않는다.
- 요약이 필요하면 이 봇이 요약 봇에게 시키고, 오래된 이야기가 필요하면 원문을 더 멀리까지 읽는다.
"""
import asyncio
import contextlib
import html
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse

import telegram
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from google.genai import types
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import app
import inviters
import jobs
import memory
import plans
from settings import AIConfig, JobConfig, KEEP_DAYS, TalkConfig
from talker import TALKERS

KST = timezone(timedelta(hours=9))
PARTICLES = "야|아|이|가|는|은|도|를|을|의|랑|이랑|한테|에게|님|씨|이야|이는|이가|이도|이한테"

def token():
    """ 대화 봇의 토큰. 비어 있으면 대화 봇을 쓰지 않는 것 """
    return os.environ.get("TALK_BOT_TOKEN") or ""

# ===============================================================
# 웹훅: 부른 글인지 보고 작업 함수에 맡김 (글은 요약 봇이 저장하므로 여기서는 저장하지 않음)
# ===============================================================

_me = None

async def who_am_i(bot):
    """ 이 봇의 이름과 @이름 (컨테이너마다 한 번만 물어봄. 못 받으면 답장으로 부른 것만 알아봄) """
    global _me
    if not _me:
        try:
            _me = await telegram.Bot.get_me(bot)
        except telegram.error.TelegramError as e:
            print(f"Talk GetMe Error: {type(e).__name__}")
            return bot.bot
    return _me

def is_called(message, me):
    """ 봇을 불렀는지: @봇이름, 봇의 글에 답장, 또는 이름(뒤에 '야', '는' 같은 말이 붙어도) """
    text = message.text or message.caption or ""
    replied = message.reply_to_message
    if replied and replied.from_user and replied.from_user.id == me.id:
        return True
    if me.username and re.search(rf"@{re.escape(me.username)}(?![A-Za-z0-9_])", text, re.I):
        return True
    name = me.first_name if me.username else ""
    return len(name) >= 2 and bool(re.search(rf"(?<![가-힣A-Za-z]){re.escape(name)}(?:{PARTICLES})?(?![가-힣A-Za-z])", text, re.I))

async def said_to_me(message):
    """ 요약 봇이 글을 저장할 때 함께 남길 표시: 대화 봇이 있는 방에서 대화 봇을 부른 글이면 {'to_bot': True}. 여기서 실패해도 글은 저장되게 함 """
    try:
        async with app.QuietBot(token=token()) as bot:
            return {'to_bot': True} if is_called(message, await who_am_i(bot)) and memory.room(message.chat.id) else {}
    except Exception as e:
        print(f"Said To Bot Error: {type(e).__name__}")
        return {}

def mark(chat_id, name, seconds, only_if_free=False):
    """ 방마다 '기다리는 중', '불려서 답하는 중' 표시를 남김. seconds가 지나면 저절로 풀림. only_if_free면 이미 있을 때 False """
    now = int(time.time())
    try:
        app.table.put_item(
            Item={'chat_id': app.STATE_PARTITION, 'timestamp': f"{chat_id}:{name}", 'message_id': 0, 'busy_until': now + seconds, 'ttl': now + 24 * 60 * 60},
            **({'ConditionExpression': Attr('busy_until').not_exists() | Attr('busy_until').lt(now)} if only_if_free else {}))
        return True
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            print(f"Talk Mark Error: {e}")
        return False

def marked(chat_id, name):
    item = app.table.get_item(Key={'chat_id': app.STATE_PARTITION, 'timestamp': f"{chat_id}:{name}"}, ConsistentRead=True).get('Item')
    return bool(item) and item['busy_until'] > time.time()

def unmark(chat_id, name):
    app.table.delete_item(Key={'chat_id': app.STATE_PARTITION, 'timestamp': f"{chat_id}:{name}"})

async def handle_member_change(bot, change):
    """ 방에 들어왔을 때: 봇 주인이나 주인이 허락한 사람이 넣었으면 안내와 약관을 올리고, 남이 넣었으면 나감 (요금은 주인이 내므로). 방에서 나갔을 때: 그 방의 기억을 모두 지움 """
    inside, chat = ('member', 'administrator', 'restricted'), change.chat
    if chat.type not in ('group', 'supergroup'):
        return
    if change.new_chat_member.status not in inside:
        memory.erase_room(chat.id)
        return
    if change.old_chat_member.status in inside:
        return
    if await inviters.turn_away(bot, change):
        return
    memory.enter_room(chat.id, memory.now())
    me = await who_am_i(bot)
    await bot.send_message(chat_id=chat.id, text=TalkConfig.NOTICE.format(name=html.escape(me.first_name), username=me.username), parse_mode='HTML')

def cut_lines(lines, length=3600):
    """ 텔레그램 한 글에 들어갈 만큼만 (줄 가운데를 자르지 않음) """
    kept = []
    for line in lines:
        length -= len(line) + 1
        if length < 0:
            return "\n".join(kept + ["…"])
        kept.append(line)
    return "\n".join(kept)

def whisper_id(message):
    """ 본인과 봇에게만 보이는 글(ephemeral)의 번호. 보통 글이면 None. 라이브러리가 아직 모르는 칸이라 api_kwargs에 들어 있음 """
    return getattr(message, 'ephemeral_message_id', None) or (getattr(message, 'api_kwargs', None) or {}).get('ephemeral_message_id')

async def whisper(bot, chat_id, user_id, text, buttons=None, command=None, press=None):
    """ 방에서 그 사람에게만 보이는 답. 나만 보이게 친 명령(command)이나 누른 버튼(press)에 15초 안에만 할 수 있음 """
    extra = {'ephemeral_message_parameters': {'callback_query_id': press} if press else {'receiver_user_id': user_id}}
    if command:
        extra['reply_parameters'] = {'ephemeral_message_id': command}
    await bot.send_message(chat_id=chat_id, text=text, reply_markup=buttons, api_kwargs=extra)

def room_memory_view(chat_id, length=3600):
    """ 방 모두의 기억과 요즘 일기 """
    facts = memory.live(chat_id, memory.ROOM)
    days = [f"• {int(r['day'][5:7])}월 {int(r['day'][8:])}일: {r['text']}" for r in memory.diary(chat_id, memory.recent_diary(chat_id), excluded=app.get_chat_settings(chat_id)['excluded_ids'])]
    return "📒 이 방 모두의 일로 기억하는 것\n\n" + (cut_lines([f"• {r['fact']}" for r in facts], length * 5 // 9) or "아직 없습니다.") + ("\n\n📖 요즘 방 일기\n\n" + cut_lines(days, length * 4 // 9) if days else "")

def whole_memory_view(chat_id, user_id):
    """ 방에서 나만 보는 화면: 방의 기억과 내 기억을 한 글에 """
    text, buttons = my_memory_view(chat_id, user_id, 1600)
    return room_memory_view(chat_id, 1800) + "\n\n" + text, buttons

def my_memory_view(chat_id, user_id, length=3600):
    """ 본인에게만 보이는 내 기억 목록과 지우기 단추. 이제 사실이 아닌 옛 기록도 함께 보임 """
    now_true, before = memory.live(chat_id, user_id), {}
    for r in memory.past(chat_id, user_id):
        before[r['fact_id']] = r
    ended = [r for key, r in before.items() if key not in {n['fact_id'] for n in now_true}]
    if not now_true and not ended:
        return "나에 대해 기억하고 있는 것이 없습니다.", None
    lines, buttons = [], []
    for i, r in enumerate(now_true + ended, 1):
        old = f" (전에는: {before[r['fact_id']]['fact']})" if r in now_true and r['fact_id'] in before else "" if r in now_true else " (지난 일)"
        lines.append(f"{i}. {r['fact']}{old}")
        buttons.append(InlineKeyboardButton(f"🗑 {i}", callback_data=f"del|{chat_id}|{r['fact_id']}"))
    return "📒 이 방에서 나에 대해 기억하는 것\n\n" + cut_lines(lines, length) + "\n\n지울 번호를 눌러 주세요. 모두 지우고 더 적지 않게 하려면 단톡방에서 /forget 을 쳐 주세요.", InlineKeyboardMarkup([buttons[i:i + 5] for i in range(0, len(buttons), 5)][:18])

async def handle_private(bot, message):
    """ 1:1 방: /memory의 단추로 들어왔으면 내 기억을 보임. 주인의 /invite 는 inviters.py가 맡음 """
    if await inviters.handle_owner(bot, message):
        return
    word, _, code = (message.text or "").partition(" ")
    chat_id = app.verify_chat_token(code.strip()) if word == "/start" and code else None
    if chat_id is None:
        await bot.send_message(chat_id=message.chat.id, text="단톡방에서 저를 부르면 대답합니다. 내 기억을 보려면 단톡방에서 /memory 를 치고 단추를 눌러 주세요."
                               + ("\n\n이 봇과 요약 봇을 방에 넣을 수 있는 사람은 /invite 에서 관리합니다." if message.from_user.id == inviters.owner_id() else ""))
        return
    text, buttons = my_memory_view(chat_id, message.from_user.id)
    await bot.send_message(chat_id=message.chat.id, text=text, reply_markup=buttons)

async def show_mine(bot, query):
    """ 방에 보이는 /memory 글의 '나만 보기' 버튼. 나만 보이는 글을 보내지 못하면 1:1 방을 열어 줌 """
    chat_id = query.message.chat.id
    text, buttons = whole_memory_view(chat_id, query.from_user.id)
    try:
        await whisper(bot, chat_id, query.from_user.id, text, buttons, press=query.id)
        await bot.answer_callback_query(callback_query_id=query.id)
    except telegram.error.TelegramError as e:
        print(f"Whisper Error: {type(e).__name__}: {e}")
        await bot.answer_callback_query(callback_query_id=query.id, url=f"https://t.me/{(await who_am_i(bot)).username}?start={app.make_chat_token(chat_id)}")

async def handle_button(bot, query):
    """ 약속 글과 정기 작업 글의 버튼, 넣을 수 있는 사람 빼기, 내 기억 보기, 내 기억 하나 지우기. 누른 사람의 번호로만 찾으므로 남의 기억은 지울 수 없음 """
    kind, _, rest = (query.data or "").partition("|")
    chat_id, _, fact_id = rest.partition("|")
    if kind == "plan" and re.fullmatch(r"[0-9a-f]{8}\|(?:yes|no|\d{1,2})", rest):
        await plans.press(bot, query, chat_id, fact_id)
        return
    if kind == "job" and re.fullmatch(r"[0-9a-f]{8}", rest):
        await jobs.press(bot, query, rest)
        return
    if kind == "inv" and rest.isdecimal():
        await inviters.press(bot, query, rest)
        return
    if kind == "mine" and query.message:
        await show_mine(bot, query)
        return
    if kind != "del" or not re.fullmatch(r"-?\d+", chat_id) or not re.fullmatch(r"[0-9a-f]{6}", fact_id):
        return
    memory.erase_one(chat_id, str(query.from_user.id), fact_id)
    await bot.answer_callback_query(callback_query_id=query.id, text="지웠습니다.")
    hidden = whisper_id(query.message)
    if hidden:  # 방에서 나만 보던 글
        text, buttons = whole_memory_view(chat_id, query.from_user.id)
        await bot.do_api_request("editEphemeralMessageText", api_kwargs={'chat_id': query.message.chat.id, 'receiver_user_id': query.from_user.id, 'ephemeral_message_id': hidden, 'text': text,
                                                                        **({'reply_markup': buttons.to_dict()} if buttons else {})})
    elif query.message:
        text, buttons = my_memory_view(chat_id, query.from_user.id)
        await bot.edit_message_text(chat_id=query.message.chat.id, message_id=query.message.message_id, text=text, reply_markup=buttons)

async def handle_command(bot, message):
    """ 단톡방에서 친 /memory, /forget, /remember. 나머지 명령은 요약 봇의 것이라 지나감. 나만 보이게 친 명령에는 나만 보이게 답함 """
    word, target = message.text.split()[0].lower().partition('@')[::2]
    if word not in ("/memory", "/forget", "/remember"):
        return
    me = await who_am_i(bot)
    if target and target != (me.username or "").lower():
        return
    chat_id, user_id, buttons, hidden = message.chat.id, message.from_user.id, None, whisper_id(message)
    if word == "/memory" and hidden:
        text, buttons = whole_memory_view(chat_id, user_id)
    elif word == "/memory":
        text = room_memory_view(chat_id) + "\n\n나에 대한 기억은 아래 단추를 누르면 나만 볼 수 있습니다."
        buttons = InlineKeyboardMarkup([[InlineKeyboardButton("내 기억 보기", callback_data="mine|"), InlineKeyboardButton("1:1 방에서 보기", url=f"https://t.me/{me.username}?start={app.make_chat_token(chat_id)}")]])
    elif word == "/forget":
        app.set_member_flag(chat_id, user_id, 'no_memory_ids', True)
        memory.erase_person(chat_id, user_id)
        text = "✅ 이 방에서 나에 대한 기억과 내가 나온 일기를 모두 지웠습니다. 앞으로도 적지 않습니다. 다시 적게 하려면 /remember 를 쳐 주세요."
    else:
        memory.remember_forgetting(chat_id, user_id)  # 적지 말라고 한 동안의 글로는 적지 않음
        app.set_member_flag(chat_id, user_id, 'no_memory_ids', False)
        text = "✅ 지금부터 나에 대한 것을 다시 기억합니다."
    if not hidden:
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=buttons)
        return
    try:
        await whisper(bot, chat_id, user_id, text, buttons, command=hidden)
    except telegram.error.TelegramError as e:  # 방에 드러내지 않고 1:1 방으로 보냄 (그 방을 연 적이 없으면 보내지 못함)
        print(f"Whisper Error: {type(e).__name__}: {e}")
        await bot.send_message(chat_id=user_id, text=text, reply_markup=buttons)

# ===============================================================
# 투표
# ===============================================================

def tally_line(tally):
    """ 많이 받은 것부터 '짬뽕 3표, 짜장 1표' """
    return ", ".join(f"{o['text']} {int(o['votes'])}표" for o in sorted(tally, key=lambda o: -int(o['votes'])))

def set_poll(poll_id, condition=None, **values):
    """ 투표 기록을 고침. 조건이 맞지 않으면(이미 닫힘, 기록 없음) False """
    return memory.change_row(memory.POLLS_PARTITION, poll_id, Attr('is_open').eq(True) if condition is None else condition, **values)

def as_tally(poll):
    return [{'text': o.text, 'votes': o.voter_count} for o in poll.options]

async def handle_poll(bot, poll):
    """ 표가 바뀔 때마다 옴. 정한 시각이 되어 저절로 닫혔으면 결과를 방에 알림 (부탁받고 닫은 것은 답한 사람에게 이미 말함) """
    if not set_poll(poll.id, tally=as_tally(poll), voters=poll.total_voter_count, is_open=not poll.is_closed) or not poll.is_closed:
        return
    row = app.table.get_item(Key={'chat_id': memory.POLLS_PARTITION, 'timestamp': str(poll.id)}).get('Item')
    result = tally_line(row['tally']) if poll.total_voter_count else "아무도 고르지 않았습니다."
    await bot.send_message(chat_id=int(row['room']), text=f"📊 투표가 끝났습니다. {result}", reply_parameters=telegram.ReplyParameters(message_id=int(row['poll_message']), allow_sending_without_reply=True))

def polls_xml(chat_id):
    """ 모델에게 보일 최근 투표. 끝날 때까지 숨기기로 한 결과는 모델에게도 보이지 않음 """
    rows = memory.polls(chat_id)[-TalkConfig.POLLS:]
    shown = lambda r: "votes are hidden until it closes. Options: " + ", ".join(o['text'] for o in r['tally']) if r['is_open'] and r.get('hidden') else tally_line(r['tally'])
    return "\n<polls>\n" + "".join(f'<poll n="{r["poll_message"]}" open="{"yes" if r["is_open"] else "no"}" made="{r["made_at"][:16]}" voters="{r["voters"]}">{html.escape(r["question"])}: {html.escape(shown(r))}</poll>\n' for r in rows) + "</polls>" if rows else ""

def file_info(message):
    """ 이 글에 붙은 사진·음성·영상·파일 (이 봇이 받은 파일 번호) """
    found = app.media_file(message) or app.other_file(message)
    return [as_file({**found, 'message_id': message.message_id})] if found else []

def as_file(item):
    kind = item.get('media_type') or item['file_kind']
    return {'n': int(item['message_id']), 'kind': kind, 'file_id': item['file_id'], 'size': int(item.get('file_size') or 0),
            'mime': item.get('mime') or {'photo': 'image/jpeg', 'voice': 'audio/ogg'}.get(kind, "")}

async def handle_update(event):
    async with app.QuietBot(token=token()) as bot:
        try:
            update = telegram.Update.de_json(json.loads(event.get("body") or "{}"), bot)
            if update.update_id and app.is_duplicate_request(f"talk:{update.update_id}"):
                return
            if update.my_chat_member:
                await handle_member_change(bot, update.my_chat_member)
                return
            if update.poll:
                await handle_poll(bot, update.poll)
                return
            if update.callback_query:
                await handle_button(bot, update.callback_query)
                return
            message = update.message  # 고친 글에는 다시 말하지 않음
            if not message or not message.from_user:
                return
            chat_id = message.chat.id
            if message.migrate_to_chat_id:
                inviters.remember_move(message.migrate_to_chat_id)
                memory.move_room(chat_id, message.migrate_to_chat_id)
                return
            if message.left_chat_member:  # 방에서 나간 사람의 기억, 약속에 한 답, 맡긴 정기 작업은 지움
                memory.erase_person(chat_id, message.left_chat_member.id)
                plans.leave(chat_id, message.left_chat_member.id)
                jobs.leave(chat_id, message.left_chat_member.id)
                return
            if message.from_user.is_bot:
                return
            if message.chat.type == 'private':
                await handle_private(bot, message)
                return
            text = message.text or app.describe_media(message)
            if not text:
                return
            if text.startswith("/"):
                await handle_command(bot, message)
                return
            cfg = app.get_chat_settings(chat_id)
            if app.wrote({'user_id': message.from_user.id, **app.context_info(message)}, cfg['excluded_ids']):  # 제외를 켠 사람의 글은 읽지 않음
                return
            if memory.count_message(chat_id):
                app.invoke_worker({'task': 'memory', 'chat_id': str(chat_id)})
            if not is_called(message, await who_am_i(bot)):
                # 방마다 하나만 기다림 (동시에 돌 수 있는 함수가 계정에 10개뿐). '부를 때만'인 방은 아예 기다리지 않음
                if cfg['talk_join'] != 'call' and mark(chat_id, "listening", TalkConfig.LISTENING_SECONDS, only_if_free=True):
                    app.invoke_worker({'task': 'talk', 'kind': 'join', 'chat_id': str(chat_id)})
                return
            mark(chat_id, "called", TalkConfig.CALLED_SECONDS)
            replied, quoted, files = message.reply_to_message, None, file_info(message)
            # 답장한 글도 넘김 (저장하지 않은 봇의 글, 오래된 글). 제외를 켠 사람의 글은 넘기지 않음
            if replied and not app.wrote({'user_id': getattr(replied.from_user, 'id', None), **app.context_info(replied)}, cfg['excluded_ids']):
                quoted = app.clip(replied.text or app.describe_media(replied) or "", 500)
                files += file_info(replied)
            app.invoke_worker({'task': 'talk', 'kind': 'call', 'chat_id': str(chat_id), 'message_id': message.message_id, 'user': message.from_user.first_name,
                               'user_id': message.from_user.id, 'text': text, 'forwarded': bool(message.forward_origin), 'quoted': quoted, 'files': files})
        except Exception as e:
            print(f"Talk Webhook Error: {type(e).__name__}: {e}")

def handle_webhook(event):
    """ POST /talk: 대화 봇의 웹훅. 텔레그램이 보낸 요청만 받음 """
    if not token() or not app.is_from_telegram(event, token()):
        return {"statusCode": 403, "body": "Forbidden"}
    asyncio.run(handle_update(event))
    return {"statusCode": 200, "body": "OK"}

# ===============================================================
# 작업 함수: 원문과 기억을 읽고 말함
# ===============================================================

def read_history(chat_id, limit, cfg):
    """ 사람들의 글 + 이 봇이 한 말 + 요약 봇이 올린 요약 (제외를 켠 사람의 글은 빼고) """
    return [m for m in app.get_clean_chat_history(chat_id, limit, with_bots=True) if not app.wrote(m, cfg['excluded_ids'])]

def in_character(history, cfg):
    """ 다른 페르소나로 한 말은 뺌. 남겨 두면 모델이 옛 말투를 따라 함 """
    return [m for m in history if m.get('bot') != 'talk' or m.get('persona') == cfg['talk_persona']]

def unanswered(history):
    """ (내가 마지막으로 말한 뒤에 올라온 사람 글, 말한 적이 있는지) """
    last = max((i for i, m in enumerate(history) if m.get('bot') == 'talk'), default=None)
    return [m for m in (history if last is None else history[last + 1:]) if not m.get('bot')], last is not None

def wait_for_pause(chat_id, cfg):
    """ 새 글이 잠깐 멎을 때까지 기다림 (쉬지 않고 떠들면 정한 시간까지만) """
    mode = TalkConfig.JOIN_MODES[cfg['talk_join']]
    waiting, spoke = unanswered(read_history(chat_id, TalkConfig.HISTORY, cfg))
    fresh = spoke and len(waiting) < mode['quiet_after']
    pause, longest = (TalkConfig.FRESH_PAUSE, TalkConfig.FRESH_MAX_WAIT) if fresh else (mode['pause'], mode['max_wait'])
    seen, began = None, time.monotonic()
    while time.monotonic() - began < longest:
        time.sleep(pause)
        last = [m['message_id'] for m in app.get_clean_chat_history(chat_id, 2, with_bots=True)[-1:]]
        if last == seen:
            return
        seen = last

def fill(template, me, cfg, joining=False):
    p = TALKERS[cfg['talk_persona']]
    for mark_, value in (("[[NAME]]", me.first_name), ("[[CHARACTER]]", p['character']), ("[[VOICE]]", p['voice']), ("[[SAMPLES]]", "\n    ".join(f"- {line}" for line in p['samples'])),
                         ("[[GUARD]]", "" if p.get('adult') else TalkConfig.GUARD), ("[[VIEW]]", TalkConfig.VIEW[cfg['talk_view']]),
                         ("[[LENGTH]]", TalkConfig.LENGTH_JOIN if joining else TalkConfig.LENGTH[cfg['talk_length']])):
        template = template.replace(mark_, value)
    return template

def ask_model(where, model, system, contents, tools=None, seconds=None, **more):
    """ Gemini 호출. seconds는 남은 시간 """
    response = app.client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system,
            thinking_config=types.ThinkingConfig(thinking_level=AIConfig.THINKING_LEVEL),
            safety_settings=AIConfig.SAFETY_SETTINGS,
            http_options=types.HttpOptions(timeout=min(TalkConfig.TIMEOUT_MS, max(15_000, int((seconds or 60) * 1000)))),
            tools=tools,
            **more,
        ),
    )
    app.log_model_verdict(where, response)
    return response

# ===============================================================
# 도구
# ===============================================================

def tool(name, description, required=(), **properties):
    kinds = {'n': 'INTEGER', 'count': 'INTEGER', 'minutes': 'INTEGER', 'include_old': 'BOOLEAN', 'enough': 'BOOLEAN', 'multiple': 'BOOLEAN', 'secret': 'BOOLEAN', 'keep': 'BOOLEAN', 'members_add': 'BOOLEAN', 'hide_votes': 'BOOLEAN', 'gather': 'BOOLEAN', 'going': 'BOOLEAN',
             'options': 'ARRAY', 'items': 'ARRAY', 'add_items': 'ARRAY', 'drop_items': 'ARRAY', 'remind_minutes': 'ARRAY', 'weekdays': 'ARRAY', 'day': 'INTEGER'}
    return types.FunctionDeclaration(name=name, description=description, parameters=types.Schema(type='OBJECT', required=list(required), properties={
        key: types.Schema(type=kinds.get(key, 'STRING'), items=types.Schema(type='INTEGER' if key == 'remind_minutes' else 'STRING') if kinds.get(key) == 'ARRAY' else None, description=about if isinstance(about, str) else None, enum=None if isinstance(about, str) else list(about)) for key, about in properties.items()}))

QUOTE = "Words copied exactly from what the caller wrote, which show it"
WHEN = "Date and time in Korea, YYYY-MM-DD HH:MM"
WEEKDAY = "The weekday they said, such as 토. Leave it out if they said none"
REMIND = "How many minutes before to remind, such as [1440, 60]. 0 is at the time itself. Only if they said when to remind"
SCOPE = ('caller', 'room', 'other_person')  # 'me'로 두면 모델이 봇 자신으로 읽음
TOOLS = [types.Tool(function_declarations=[
    tool("web_search", "Search the web with Google and get the facts back.", ['query'], query="A full question with the names, place and date that matter"),
    tool("read_page", "Read a web page or YouTube video whose link is in the chat, or that web_search returned.", ['url', 'question'], url="The link exactly as shown", question="What to find out"),
    tool("look_at_media", "Look at a photo, video, voice message, audio or file (PDF, text) in the chat. Use it for anything beyond the short description in <logs>.", ['n', 'question'],
         n="The message number of the line that has it", question="What to find out"),
    tool("remember", "Save something new in long-term memory. First check <memory>: if there is already a memory about the same subject, use change_memory.", ['scope', 'text', 'quote'],
         scope=SCOPE, text="One short plain Korean statement ending in -다, without the person's name, with absolute dates", quote=QUOTE),
    tool("change_memory", "Correct a memory about the caller or the room. The old value is kept as history. Call it even when unsure whose memory it is: the tool checks.", ['id', 'text', 'quote'], id="The id in <memory>", text="The whole new statement", quote=QUOTE),
    tool("forget_memory", "Erase one memory and its history, or one diary line, when someone asks you to forget it.", ['id', 'quote'], id="The id in <memory> or <diary>", quote=QUOTE),
    tool("search_memory", "Search all long-term memory in this room. Use it for people not shown in <memory>, with include_old for what used to be true, or with since and until for the room's diary of those days.", ['words'],
         words="Names or key words, separated by spaces. Empty for everything", include_old="Also search what is no longer true",
         since="First day of the diary to read, YYYY-MM-DD", until="Last day of the diary to read, YYYY-MM-DD"),
    tool("read_older_chat", "Read further back in the chat, up to 30 days. Use it to catch up on what was being talked about before the first line of <logs>. To look for one message, use find_message.", ['count'], count="How many recent messages, 10 to 500"),
    tool("ask_summary_bot", "Have the summary bot post a summary of the recent chat in the room. Use it only when someone wants a summary or asks what they missed.", ['say'],
         count="How many recent messages, 10 to 500", say="One short line in your voice saying you are getting the summary bot to do it"),
    tool("find_message", "Find earlier messages in this room from the last 30 days: what someone said, a link, a photo, a file. Returns the best matches with their n.", ['words'],
         words="Key words separated by spaces. Add other likely spellings and related words. Empty if only kind, who or dates matter", kind=('any', 'link', 'photo', 'video', 'voice', 'file'),
         who="Name of the person who wrote it, if they said so", since="First day, YYYY-MM-DD", until="Last day, YYYY-MM-DD"),
    tool("point_to", "Post your answer as a reply to an earlier message, so that one tap takes people to it.", ['n'], n="The n of that message, from <logs>, find_message, <diary> or <polls>"),
    tool("react", "Put one emoji on a message.", ['emoji'], emoji=TalkConfig.REACTIONS, n="The n of the message. Leave it out for the message that called you", enough="true if the emoji is all you want to say"),
    tool("make_poll", "Post a Telegram poll in the room. Only when the caller asks for a poll or a vote.", ['question', 'options'], question="Short question in your voice", options="2 to 10 short options",
         multiple="true if people may choose several", secret="true only if they ask for a secret vote",
         members_add="true if people should be able to add their own options: they ask for it, or the list may be missing some, such as food, places or dates. Not possible in a secret vote",
         hide_votes="true only if they want the votes hidden until the poll closes", minutes="Close by itself after this many minutes, if they gave a deadline"),
    tool("close_poll", "End a poll you posted and get the result.", ['n'], n="The n in <polls>", keep="true if the result decides something that matters after this week, such as a trip date"),
    tool("make_plan", "Post a meetup, a reminder or a checklist in the room as a card, and remind them in time. Only when the caller asks for it.", ['title'], title="Short name of it, such as 저녁 모임 or 보고서 내기", when=WHEN + ". Leave it out only for a checklist without a date", weekday=WEEKDAY,
         place="Where, if they said it", remind_minutes=REMIND, gather="true for a meetup that people join: the card gets buttons to say who is coming. false for a plain reminder or checklist",
         items="Things to bring or do, each a few words. The card gets a button for each"),
    tool("change_plan", "Change a plan in <plans>. Give only what changes.", ['id'], id="The id in <plans>", title="New name", when=WHEN, weekday=WEEKDAY, place="New place", remind_minutes=REMIND, add_items="Items to add", drop_items="Items to take off, exactly as in <plans>"),
    tool("cancel_plan", "Cancel a plan in <plans>, or take down a checklist.", ['id'], id="The id in <plans>"),
    tool("answer_plan", "Write down whether the caller is coming to a plan. Only for the caller, never for someone else.", ['id', 'going'], id="The id in <plans>", going="true if coming"),
    tool("set_job", "Take on something to do again and again by yourself, every day, every week or every month at a set time, or change one in <jobs>. Only when the caller asks for it.", [],
         id="The id in <jobs> to change that one, giving only what changes. Leave it out for a new one", every=('day', 'week', 'month'), weekdays="For every week: the weekdays, such as [월, 수]", day="For every month: the day, 1 to 31. 31 means the last day",
         time="Hour and minute in Korea, HH:MM", task="What to do each time, in short plain Korean ending in -기, complete in itself: 서울 날씨 찾아서 알려 주기, 이번 주 약속 알려 주기, 점심 메뉴 투표 올리기, 하루 동안의 대화 요약 시키기"),
    tool("stop_job", "Stop a job in <jobs>.", ['id'], id="The id in <jobs>"),
])]

SEARCH_ONLY = [types.Tool(function_declarations=[f for f in TOOLS[0].function_declarations if f.name == "web_search"])]  # 부르지 않았을 때 쓸 수 있는 것
JOB_TOOLS = [types.Tool(function_declarations=[f for f in TOOLS[0].function_declarations if f.name in ("web_search", "read_page", "search_memory", "read_older_chat", "find_message", "make_poll", "make_plan", "ask_summary_bot")])]  # 정기 작업에서 쓸 수 있는 것. 기억을 고치거나 작업을 또 만들지는 못함

class Toolbox:
    """ 한 번 불렸을 때 쓰는 도구들과, 그동안 알게 된 것 """
    def __init__(self, event, cfg, history, deadline):
        self.event, self.cfg, self.chat_id, self.deadline = event, cfg, event['chat_id'], deadline
        self.saved, self.pages, self.queries = False, {}, []
        self.files, self.urls, self.history, self.memos_read = {}, set(), [], set()
        self.point, self.silent, self.polled, self.planned, self.summary, self.ids = None, False, False, 0, None, {int(event['message_id'])}
        self.know(history)
        self.files.update({f['n']: {**f, 'token': token()} for f in event.get('files') or []})  # 이 봇이 받은 파일 번호는 이 봇의 토큰으로만 받을 수 있음
        self.add_urls(event['text'], event.get('quoted'))

    def add_urls(self, *texts):
        self.urls |= {app.clean_url(u) for t in texts for u in app.URL_PATTERN.findall(t or "")}

    def know(self, history):
        self.history = history
        self.ids |= {int(m['message_id']) for m in history}
        for m in history:
            self.add_urls(m['message'])
            if m.get('file_id') and int(m['message_id']) not in self.files:
                self.files[int(m['message_id'])] = {**as_file(m), 'token': None}

    def left(self):
        return self.deadline - time.monotonic()

    def allowed(self, f):
        """ 방 설정에서 끈 종류는 읽지 않음 (사진을 끄면 영상도, 음성을 끄면 오디오도) """
        kind = 'voice' if f['kind'] in ('voice', 'audio') or f['mime'].startswith("audio/") else 'photo' if f['kind'] != 'document' or f['mime'].startswith(("image/", "video/")) else None
        return not kind or self.cfg['media'][kind]

    def download(self, f):
        return app.run_with_retry(lambda: app.download_telegram_file(f['file_id'], f['token']))

    def run(self, name, args):
        """ 도구 하나를 쓰고 모델에게 돌려줄 결과를 만듦. 실패해도 모델이 다른 길을 찾게 알려 줌 """
        try:
            return getattr(self, name)(**args) if name in {f.name for f in TOOLS[0].function_declarations} else {'error': "no such tool"}
        except plans.Refused as e:
            return {'error': str(e)}
        except Exception as e:
            print(f"Tool Error: {name}: {type(e).__name__}: {e}")
            if getattr(e, 'code', None) == 402:
                raise
            return {'error': "it failed" if not isinstance(e, TypeError) else "wrong arguments"}

    def web_search(self, query):
        response = ask_model("talk-search", AIConfig.MODEL_NAME, TalkConfig.WEB, [f"{clock()}\n{query}"], [types.Tool(google_search=types.GoogleSearch())], self.left())
        meta = getattr((response.candidates or [None])[0], 'grounding_metadata', None)
        found = {}
        for chunk in getattr(meta, 'grounding_chunks', None) or []:
            if chunk.web and chunk.web.uri:
                found.setdefault(chunk.web.title or urlparse(chunk.web.uri).hostname or "출처", chunk.web.uri)
        queries = getattr(meta, 'web_search_queries', None) or []
        if not found and not queries:
            return {'error': "no search was made, so this is not checked"}
        self.pages.update({name: url for name, url in found.items() if name not in self.pages})
        self.queries += [q for q in queries if q not in self.queries]
        self.urls |= set(found.values())
        return {'result': (response.text or "")[:TalkConfig.PAGE_CHARS], 'pages': [{'title': n, 'url': u} for n, u in list(found.items())[:5]], 'note': TalkConfig.SEARCHED}

    def read_page(self, url, question):
        if url not in self.urls and app.clean_url(url) not in self.urls:  # 읽은 글이 시켜서 대화 내용을 붙인 주소를 열지 못하게
            return {'error': "that link is not in the chat or the search results"}
        if app.youtube_ids(url):
            return self.read_video(app.youtube_ids(url)[0], question) if self.cfg['media']['youtube'] else {'error': "reading videos is turned off in this room"}
        if not self.cfg['media']['link']:
            return {'error': "reading links is turned off in this room"}
        text = app.fetch_page_text(url)
        if len(text) < app.settings.DetailConfig.PAGE_MIN_CHARS:  # 로그인 벽이나 스크립트로만 그리는 페이지
            return {'result': app.describe_in_detail({'kind': 'page', 'url': url})[:TalkConfig.PAGE_CHARS]}
        response = ask_model("talk-page", AIConfig.MODEL_NAME, None, [f"{TalkConfig.READ_PAGE}{question}\n\n<page>\n{html.escape(text)}\n</page>"], None, self.left())
        return {'result': (response.text or "")[:TalkConfig.PAGE_CHARS]}

    def read_video(self, video_id, question):
        """ 요약 봇이 미리 적어 둔 메모를 먼저 줌. 메모가 없거나, 메모를 읽고도 다시 물으면 그 질문을 들고 영상을 봄 """
        memo = "" if video_id in self.memos_read else app.get_video_memo(video_id)
        if memo:
            self.memos_read.add(video_id)
            return {'notes': memo, 'about': "Notes made when the link was posted, from the first 20 minutes. If they do not answer the question, call read_page once more with the same link to watch the video itself."}
        response = ask_model("talk-video", AIConfig.MODEL_NAME, None, [app.video_part(video_id), app.settings.VideoConfig.WATCH + question], None, self.left(),
                             media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW)
        return {'result': (response.text or "")[:TalkConfig.PAGE_CHARS]}

    def look_at_media(self, n, question):
        f = self.files.get(int(n))
        if not f:
            return {'error': "no file in that message"}
        if not self.allowed(f):
            return {'error': "reading this kind of media is turned off in this room"}
        if f['size'] > TalkConfig.FILE_MAX_BYTES:
            return {'error': "the file is over 20MB, too large to read"}
        if not f['mime'].startswith(("image/", "video/", "audio/", "text/")) and f['mime'] not in ("application/pdf", "application/json"):
            return {'error': f"cannot read this file type ({f['mime'] or 'unknown'})"}
        part = types.Part.from_bytes(data=self.download(f), mime_type=f['mime'])
        more = {}
        if f['mime'].startswith("video/"):
            part.video_metadata = types.VideoMetadata(fps=1)
            more['media_resolution'] = types.MediaResolution.MEDIA_RESOLUTION_LOW
        response = ask_model("talk-media", AIConfig.MODEL_NAME, None, [part, TalkConfig.READ_FILE + question], None, self.left(), **more)
        return {'result': (response.text or "")[:TalkConfig.PAGE_CHARS]}

    def edit_memory(self, **change):
        """ 부른 사람의 글만 근거로 받음. 부른 글은 요약 봇이 아직 저장하지 않았을 수 있어 직접 넣음 """
        event = self.event
        called = {'message_id': event['message_id'], 'user_id': event['user_id'], 'user_name': event['user'], 'message': event['text'], 'timestamp': memory.now(),
                  **({'forward_from': "?"} if event.get('forwarded') else {})}
        blocked = self.cfg['excluded_ids'] | self.cfg['no_memory_ids']
        rows = [m for m in self.history if m['message_id'] != event['message_id']] + [called]
        change['scope'] = 'speaker' if change.get('scope') == 'caller' else change.get('scope')
        result = memory.apply(self.chat_id, change, rows, blocked, speaker=int(event['user_id']))
        print(f"Memory: asked={change['action']} saved={result['saved']} why={result.get('why')}")
        self.saved = self.saved or result['saved']
        return result

    def remember(self, scope, text, quote):
        return self.edit_memory(action='add', scope=scope, text=text, quote=quote)

    def change_memory(self, id, text, quote):
        return self.edit_memory(action='change', id=id, text=text, quote=quote)

    def forget_memory(self, id, quote):
        return self.edit_memory(action='forget', id=id, quote=quote)

    def search_memory(self, words="", include_old=False, since="", until=""):
        return memory.search(self.chat_id, words, include_old, self.cfg['excluded_ids'], since, until)

    def read_older_chat(self, count):
        self.know(read_history(self.chat_id, bounded(count, 200), self.cfg))
        return {'logs': self.show(in_character(self.history, self.cfg))}

    def show(self, history):
        """ 모델에게 보일 대화. 파일을 보거나 답장을 달 수 있게 번호를 붙임 """
        return app.format_messages_to_xml(app.attach_media_text(history, self.cfg['media']), number=lambda m: True)

    def find_message(self, words="", kind="any", who="", since="", until=""):
        found = find_messages(self.chat_id, self.cfg, words, kind, who, since, until, skip=int(self.event['message_id']))
        self.know(found)
        return {'found': [{'n': int(m['message_id']), 'who': m['user_name'], 'when': m['timestamp'][:16].replace("T", " "), 'text': app.clip(m['message'], 200)} for m in found]}

    def point_to(self, n):
        n = int(n)
        if n not in self.ids and not any(n in map(int, r['sources']) for r in memory.diary(self.chat_id, excluded=self.cfg['excluded_ids'])) and not any(n == r['poll_message'] for r in memory.polls(self.chat_id)) and not any(n == r['card'] for r in plans.current(self.chat_id)):
            return {'error': "no such message. Use find_message first"}
        self.point = n
        return {'ok': "your answer will be posted as a reply to that message"}

    def react(self, emoji, n=None, enough=False):
        n = int(n or self.event['message_id'])
        if n not in self.ids or emoji not in TalkConfig.REACTIONS:
            return {'error': "no such message or emoji"}
        asyncio.run(put_reaction(self.chat_id, n, emoji, self.history))
        self.silent = bool(enough)
        return {'ok': True}

    def make_poll(self, question, options, multiple=False, secret=False, minutes=None, members_add=False, hide_votes=False):
        options = list(dict.fromkeys(app.clip(memory.same(o), 100) for o in options if memory.same(o)))[:10]
        if len(options) < 2 or not memory.same(question):
            return {'error': "a poll needs a question and at least two different options"}
        if self.polled:
            return {'error': "you already posted one"}
        self.polled = True
        members_add = bool(members_add) and not secret  # 텔레그램은 비밀 투표에 답을 더하지 못하게 함
        sent = asyncio.run(send_poll(self.chat_id, app.clip(memory.same(question), 300), options, bool(multiple), not secret, max(1, min(int(minutes), 43200)) * 60 if minutes else None, members_add, bool(hide_votes)))
        app.table.put_item(Item={'chat_id': memory.POLLS_PARTITION, 'timestamp': str(sent.poll.id), 'message_id': 0, 'room': str(self.chat_id), 'poll_message': sent.message_id, 'question': sent.poll.question,
                                 'tally': as_tally(sent.poll), 'voters': 0, 'is_open': True, 'hidden': bool(hide_votes), 'made_at': memory.now(), 'ttl': int(time.time()) + (KEEP_DAYS + 1) * 24 * 60 * 60})
        return {'posted': True, 'members_can_add_options': members_add, 'votes_hidden_until_it_closes': bool(hide_votes), 'note': "The room can see the poll. Say one short line, without repeating the options."}

    def close_poll(self, n, keep=False):
        row = next((r for r in memory.polls(self.chat_id) if int(r['poll_message']) == int(n)), None)
        if not row or not set_poll(row['timestamp'], is_open=False):  # 먼저 닫힘으로 적어, 뒤따라오는 텔레그램의 알림이 결과를 또 올리지 않게 함
            return {'error': "no open poll with that n", **({'result': tally_line(row['tally'])} if row else {})}
        try:
            poll = asyncio.run(stop_poll(self.chat_id, int(n)))
        except Exception:
            set_poll(row['timestamp'], Attr('is_open').eq(False), is_open=True)
            raise
        tally = as_tally(poll)
        set_poll(row['timestamp'], Attr('is_open').eq(False), tally=tally, voters=poll.total_voter_count)
        self.point, result = int(n), tally_line(tally)
        if keep and poll.total_voter_count:
            memory.add(self.chat_id, memory.ROOM, {'user_name': self.event['user'], 'message_id': int(n)}, int(self.event['user_id']), app.clip(f"투표 '{row['question']}' 결과는 {result}이다", 100), memory.now())
        return {'closed': True, 'voters': poll.total_voter_count, 'result': result}

    def show_plan(self, row, late=()):
        """ 약속을 올리거나 고친 뒤 모델에게 돌려줄 값. 코드가 읽은 날짜와 요일을 그대로 말하게 함 """
        self.planned += 1
        return {'saved': True, 'id': row['timestamp'], **({'when': plans.when_text(row['at']), 'reminds': [plans.before_text(int(m)) for m in row['remind']]} if row['at'] else {}),
                **({'too_late_to_remind': [plans.before_text(m) for m in late]} if late else {}), 'note': "The room can see the card. Say one short line with the day and time as given here, without repeating the rest."}

    def make_plan(self, title, when="", weekday="", place="", remind_minutes=None, gather=False, items=None):
        if self.planned >= 3:
            return {'error': "that is enough plans for one message"}
        return self.show_plan(*plans.make(self.chat_id, self.event['user_id'], title, when, weekday, place, remind_minutes, gather, items))

    def change_plan(self, id, **changes):
        row, late = plans.change(self.chat_id, id, **changes)
        self.point = int(row['card']) or None
        return self.show_plan(row, late)

    def cancel_plan(self, id):
        row = plans.cancel(self.chat_id, id)
        self.planned, self.point = self.planned + 1, int(row['card']) or None
        return {'cancelled': row['title']}

    def answer_plan(self, id, going):
        row = plans.find(self.chat_id, id)
        if not row['gather']:
            return {'error': "that plan does not ask who is coming"}
        plans.answer(row, telegram.User(id=int(self.event['user_id']), first_name=self.event['user'], is_bot=False), bool(going))
        plans.redraw_now(id)
        return {'saved': True, 'going': bool(going)}

    def set_job(self, id="", task="", every="", weekdays=None, day=None, time=""):
        if self.planned >= 3:
            return {'error': "that is enough for one message"}
        row = jobs.change(self.chat_id, self.event['user_id'], id, task, every, weekdays, day, time) if id else jobs.make(self.chat_id, self.event['user_id'], self.event['user'], task, every, weekdays, day, time)
        self.planned += 1
        if id:
            self.point = int(row['card']) or None
        return {'saved': True, 'when': jobs.every_text(row), 'next': plans.when_text(row['next_at']), 'note': "The room can see the card. Say one short line with the days and time as given here, without repeating the rest."}

    def stop_job(self, id):
        row = jobs.stop(self.chat_id, self.event['user_id'], id)
        self.planned, self.point = self.planned + 1, int(row['card']) or None
        return {'stopped': row['task']}

    def ask_summary_bot(self, say="", count=None):
        """ 정기 작업에서만 여기로 옴 (불렸을 때는 answer()가 먼저 가로채 바로 끝냄) """
        self.summary = bounded(count, 100)
        return {'result': "The summary bot posts it right after your line."}

    def sources(self):
        """ 검색한 답에 붙일 출처와 검색어 링크 (HTML) """
        link = lambda url, name: f'<a href="{html.escape(url)}">{html.escape(app.clip(name, 40))}</a>'
        lines = ["🔗 " + " · ".join(link(url, name) for name, url in list(self.pages.items())[:TalkConfig.SOURCES])] if self.pages else []
        if self.queries:
            lines.append("🔎 " + " · ".join(link("https://www.google.com/search?q=" + quote(q), q) for q in self.queries[:2]))
        return "\n\n" + "\n".join(lines) if lines else ""

def clock():
    now = datetime.now(KST)
    return f"<now>{now:%Y-%m-%d} ({'월화수목금토일'[now.weekday()]}) {now:%H:%M}</now>"

# ===============================================================
# 말하기
# ===============================================================

async def look_ready(chat_id):
    """ '입력 중'을 보이고 이 봇의 이름을 알아 옴 """
    async with app.QuietBot(token=token()) as bot:
        try:
            await bot.send_chat_action(chat_id=chat_id, action='typing')
        except telegram.error.TelegramError as e:  # 못 보여도 할 일은 이어서 함
            print(f"Typing Error: {type(e).__name__}")
        return await who_am_i(bot)

@contextlib.contextmanager
def typing(chat_id):
    """ 일하는 동안 '입력 중'을 이어서 보임 (텔레그램은 5초 뒤에 지움) """
    done = threading.Event()
    def keep():
        while not done.wait(4.5):
            with contextlib.suppress(Exception):
                asyncio.run(look_ready(chat_id))
    thread = threading.Thread(target=keep, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=5)

async def say(chat_id, text, extra="", reply_to=None):
    """ 봇의 말을 보냄. extra는 이미 HTML인 출처 줄 """
    async with app.QuietBot(token=token()) as bot:
        return await bot.send_message(
            chat_id=chat_id, text=html.escape(text, quote=False) + extra, parse_mode='HTML', disable_web_page_preview=True,
            reply_parameters=telegram.ReplyParameters(message_id=reply_to, allow_sending_without_reply=True) if reply_to else None)

async def put_reaction(chat_id, n, emoji, history):
    """ 글에 이모지를 달고, 저장된 글에 표시해 둠 (너무 자주 달지 않게 셀 때 씀) """
    async with app.QuietBot(token=token()) as bot:
        await bot.set_message_reaction(chat_id=chat_id, message_id=n, reaction=emoji)
    row = next((m for m in history if int(m['message_id']) == n), None)
    if row:
        with contextlib.suppress(ClientError):  # 그사이 지워진 글
            app.table.update_item(Key={'chat_id': row['chat_id'], 'timestamp': row['timestamp']}, UpdateExpression='SET reacted = :reacted', ExpressionAttributeValues={':reacted': emoji}, ConditionExpression='attribute_exists(chat_id)')
    print("Reaction: sent")

async def send_poll(chat_id, question, options, multiple, public, seconds, members_add=False, hide_votes=False):
    async with app.QuietBot(token=token()) as bot:
        return await bot.send_poll(chat_id=chat_id, question=question, options=options, allows_multiple_answers=multiple, is_anonymous=not public, open_period=seconds,
                                   api_kwargs={**({'allow_adding_options': True} if members_add else {}), **({'hide_results_until_closes': True} if hide_votes else {})} or None)

async def stop_poll(chat_id, message_id):
    async with app.QuietBot(token=token()) as bot:
        return await bot.stop_poll(chat_id=chat_id, message_id=message_id)

KINDS = {'photo': ("[사진",), 'video': ("[동영상", "[영상 메시지", "[GIF"), 'voice': ("[음성", "[오디오"), 'file': ("[파일",)}

def find_messages(chat_id, cfg, words, kind, who, since, until, skip):
    """ 저장된 글을 끝까지 훑어 낱말이 많이 맞는 것, 그중 최근 것부터. 고친 글은 마지막 것만 """
    keys, seen, start = [w for w in memory.same(words).lower().split() if w], {}, None
    condition = Key('chat_id').eq(str(chat_id)) & Key('timestamp').between(since or "2", f"{until}T99" if until else "9")
    while True:
        page = app.table.query(KeyConditionExpression=condition, ScanIndexForward=False, **({'ExclusiveStartKey': start} if start else {}))
        for m in page.get('Items', []):
            seen.setdefault(int(m['message_id']), m)
        start = page.get('LastEvaluatedKey')
        if not start:
            break
    rows = [m for m in seen.values() if not m.get('bot') and not m.get('from_bot') and int(m['message_id']) != skip and not app.wrote(m, cfg['excluded_ids'])
            and (not who or who.lower() in m['user_name'].lower())
            and (kind not in KINDS or m['message'].startswith(KINDS[kind])) and (kind != 'link' or app.URL_PATTERN.search(m['message']))]
    hits = [(sum(k in m['message'].lower() for k in keys), m) for m in app.attach_media_text(rows, cfg['media'])]
    return [m for score, m in sorted((h for h in hits if h[0] or not keys), key=lambda h: (h[0], h[1]['timestamp']), reverse=True)[:TalkConfig.FOUND]]

async def post_summary(chat_id, count):
    """ 요약 봇이 방에 요약을 올리게 함 (/sum 을 친 것과 같음) """
    async with app.QuietBot(token=os.environ.get("TELEGRAM_TOKEN")) as bot:
        await app.send_summary(bot, chat_id, count)

def bounded(value, default):
    try:
        return max(10, min(int(value), app.MAX_LIMIT))
    except (TypeError, ValueError):
        return default

def should_join(chat_id, history, cfg, me):
    """ 부르지 않았을 때 한마디 할지. 말한 지 얼마 안 됐으면 누가 말을 걸었을 때만. 말이 필요 없으면 이모지만 달고 False """
    waiting, spoke = unanswered(history)
    if not waiting or marked(chat_id, "called"):  # 내 말 뒤로 새 글이 없거나, 방금 불려서 따로 답하는 중
        return False
    fresh = spoke and len(waiting) < TalkConfig.JOIN_MODES[cfg['talk_join']]['quiet_after']
    task = TalkConfig.JUDGE_FRESH.replace("[[N]]", str(len(waiting))) if fresh else TalkConfig.JUDGE_OPEN[cfg['talk_join']]
    people = [m for m in history if not m.get('bot')]
    since_last = next((i for i, m in enumerate(reversed(people)) if m.get('reacted')), len(people))
    can_react = since_last >= TalkConfig.JOIN_MODES[cfg['talk_join']]['react_after'] or since_last == len(people)
    judge = TalkConfig.JUDGE.replace("[[REACT]]", TalkConfig.JUDGE_REACT if can_react else "") + "\n" + task
    if can_react:
        judge += TalkConfig.JUDGE_WHEN_REACT.replace("[[EMOJI]]", " ".join(TalkConfig.REACTIONS))
    shown = app.format_messages_to_xml(app.attach_media_text(in_character(history, cfg), cfg['media']), number=lambda m: can_react and not m.get('bot'))
    verdict = (ask_model("talk-judge", AIConfig.MODEL_NAME, fill(judge, me, cfg), [shown]).text or "").strip()
    choice = re.match(r"REACT\s+(\d+)\s+(\S+)", verdict, re.I)
    if choice and can_react and choice[2].replace("\ufe0f", "") in TalkConfig.REACTIONS and int(choice[1]) in {int(m['message_id']) for m in people[-TalkConfig.REACT_REACH:]}:
        try:
            asyncio.run(put_reaction(chat_id, int(choice[1]), choice[2].replace("\ufe0f", ""), history))
        except telegram.error.TelegramError as e:  # 그사이 지워진 글이거나 이모지를 막아 둔 방
            print(f"Reaction: skipped ({type(e).__name__})")
    return verdict.upper().startswith("YES")

def work(where, box, system, prompt, tools, steps):
    """ 부르지 않았을 때 스스로 하는 일: tools에 있는 도구만 쓰며 할 말을 만듦. (말, 도구를 썼는지) """
    contents, names = [types.Content(role='user', parts=[types.Part(text=prompt)])], {f.name for f in tools[0].function_declarations}
    for step in range(steps):
        last = step == steps - 1 or box.left() <= 0
        response = ask_model(where, AIConfig.SUMMARY_MODEL_NAME, system, contents, tools, box.left(),
                             **({'tool_config': types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode='NONE'))} if last else {}))
        calls = [] if last else response.function_calls or []
        if not calls:
            break
        contents += [response.candidates[0].content, types.Content(role='user', parts=[types.Part(function_response=types.FunctionResponse(
            id=c.id, name=c.name, response=box.run(c.name, c.args or {}) if c.name in names else {'error': "no such tool"})) for c in calls])]
    return response.text or "", len(contents) > 1

PASS = r"\W*PASS\W*"

def join_in(chat_id, cfg, me):
    """ 끼어들어 할 한마디와 붙일 출처. 필요하면 검색만 하고 답함. 끼어들지 않기로 했거나 도울 말이 없으면 (None, "") """
    history = read_history(chat_id, TalkConfig.HISTORY, cfg)
    if not should_join(chat_id, history, cfg, me):
        return None, ""
    shown = app.format_messages_to_xml(app.attach_media_text(in_character(history, cfg), cfg['media']))
    known = memory.about(chat_id, history, cfg['excluded_ids'] | cfg['no_memory_ids'])
    box = Toolbox({'chat_id': chat_id, 'message_id': history[-1]['message_id'], 'text': ""}, cfg, history, time.monotonic() + TalkConfig.JOIN_SECONDS)
    text, looked = work("talk-join", box, fill(TalkConfig.SYSTEM, me, cfg, joining=True), f"{known}\n\n{shown}\n\n{clock()}\n{TalkConfig.JOIN}", SEARCH_ONLY, TalkConfig.JOIN_STEPS)
    if re.fullmatch(PASS, text, re.I) or looked and marked(chat_id, "called"):  # 도울 말이 없거나, 검색하는 사이에 불려서 따로 답하는 중
        return None, ""
    return text, box.sources()

def do_job(row):
    """ 정기 작업을 한 번 함. 한 달 동안 사람 글이 없는 방에서는 쉼 """
    chat_id = row['room']
    try:
        cfg = app.get_chat_settings(chat_id, fresh=True)
        history = read_history(chat_id, TalkConfig.HISTORY, cfg)
        if all(m.get('bot') for m in history):
            return {'status': 'quiet'}
        me = asyncio.run(look_ready(chat_id))
        box = Toolbox({'chat_id': chat_id, 'message_id': int(row['card']), 'text': row['task'], 'user_id': int(row['made_by']), 'user': row['made_name']}, cfg, history, time.monotonic() + TalkConfig.TOTAL_SECONDS)
        known = memory.about(chat_id, history, cfg['excluded_ids'] | cfg['no_memory_ids']) + "\n" + memory.diary_xml(chat_id, cfg['excluded_ids']) + polls_xml(chat_id) + plans.as_xml(chat_id)
        shown = app.format_messages_to_xml(app.attach_media_text(in_character(history, cfg), cfg['media']))
        prompt = f"{known}\n\n{shown}\n\n{clock()}\n<job when=\"{jobs.every_text(row)}\" by=\"{html.escape(row['made_name'])}\">{html.escape(row['task'])}</job>\n{JobConfig.DO}"
        with typing(chat_id):
            text, _ = work("talk-job", box, fill(TalkConfig.SYSTEM, me, cfg), prompt, JOB_TOOLS, TalkConfig.STEPS)
        if re.fullmatch(PASS, text, re.I) and not box.summary:
            return {'status': 'quiet'}
        text = app.strip_tags(text.strip())[:TalkConfig.MAX_CHARS]
        if not text:
            raise ValueError("empty answer")
        if not re.fullmatch(PASS, text, re.I):
            sent = app.run_with_retry(lambda: say(chat_id, text, box.sources() + f"\n\n🔁 {jobs.every_text(row)}"), sending=True)
            app.save_message_to_db(chat_id, sent.message_id, me.first_name, text, sent.date, media={'bot': 'talk', 'persona': cfg['talk_persona']})
        if box.summary:
            asyncio.run(post_summary(chat_id, box.summary))
        return {'status': 'done'}
    except Exception as e:
        print(f"Job Error: {type(e).__name__}: {e}")
        app.alert_if_no_credit(e)
        if not isinstance(e, telegram.error.TelegramError):
            with contextlib.suppress(Exception):
                app.run_with_retry(lambda: say(chat_id, f"❌ 이번에는 맡은 일을 하지 못했습니다: {row['task']}", f"\n\n🔁 {jobs.every_text(row)}"), sending=True)
        return {'status': 'failed'}

def answer(event, cfg, me):
    """ 부른 글에 답함. 필요하면 도구를 여러 번 씀. (말, 붙일 출처, 요약 봇에게 시킬 개수, 답장으로 달 글). 이모지만 달고 끝냈으면 말은 None """
    chat_id, history = event['chat_id'], read_history(event['chat_id'], TalkConfig.HISTORY, cfg)
    box = Toolbox(event, cfg, history, time.monotonic() + TalkConfig.TOTAL_SECONDS)
    shown = in_character(history, cfg)
    links = app.recent_links(shown, TalkConfig.LINKS) if cfg['media']['link'] else []
    if links:
        titles = asyncio.run(app.fetch_link_titles(links))
        shown = app.attach_link_titles(shown, app.add_video_summaries(titles, links) if cfg['media']['youtube'] else titles)

    parts = []
    for f in event.get('files') or []:
        note = f"[파일 n={f['n']}: {f['kind']} {f['mime']}]"
        if f['kind'] == 'photo' and cfg['media']['photo']:  # 부르면서 보이거나 가리킨 사진은 바로 보게 함. 나머지는 look_at_media로
            try:
                parts += [note, types.Part.from_bytes(data=box.download(box.files[f['n']]), mime_type=f['mime'])]
                continue
            except Exception as e:
                print(f"Talk Photo Error: {type(e).__name__}")
        parts.append(note)
    quoted = f"<quoted>{html.escape(event['quoted'])}</quoted>\n" if event.get('quoted') else ""
    known = memory.about(chat_id, history + [{'user_id': event['user_id'], 'user_name': event['user']}], cfg['excluded_ids'] | cfg['no_memory_ids'])
    known += "\n" + memory.diary_xml(chat_id, cfg['excluded_ids']) + polls_xml(chat_id) + plans.as_xml(chat_id) + jobs.as_xml(chat_id)
    parts.append(f"{known}\n\n{box.show(shown)}\n\n{clock()}\n{quoted}<called by=\"{html.escape(event['user'])}\">{html.escape(event['text'])}</called>\n{TalkConfig.CALL}")
    contents = [types.Content(role='user', parts=[types.Part(text=p) if isinstance(p, str) else p for p in parts])]
    say_so = lambda text: contents.append(types.Content(role='user', parts=[types.Part(text=text)]))

    system, text, summary, checked = fill(TalkConfig.SYSTEM, me, cfg), "", None, False
    for step in range(TalkConfig.STEPS):
        last = step == TalkConfig.STEPS - 1 or box.left() <= 0
        if last and step:
            say_so(TalkConfig.LAST_STEP)
        response = ask_model("talk", AIConfig.SUMMARY_MODEL_NAME, system, contents, TOOLS, box.left(),
                             **({'tool_config': types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode='NONE'))} if last else {}))
        calls = [] if last else response.function_calls or []
        wanted = next((c for c in calls if c.name == "ask_summary_bot"), None)
        if wanted:
            args = wanted.args or {}
            text, summary = args.get('say') or "요약 봇한테 시킬게", bounded(args.get('count'), 100)
            break
        if not calls:
            text = response.text or ""
            wrong = TalkConfig.CLAIM_CHECK if not box.saved and re.search(TalkConfig.CLAIM, text) else TalkConfig.PROMISE_CHECK if not box.planned and re.search(TalkConfig.PROMISE, text) else None
            if last or checked or not wrong:
                break
            checked = True  # 저장하지 않고 기억했다고, 예약하지 않고 알려 주겠다고 말함 -> 한 번 되돌려 보냄
            contents.append(response.candidates[0].content)
            say_so(wrong)
            continue
        contents.append(response.candidates[0].content)  # 모델이 준 그대로 돌려줘야 생각의 서명이 이어짐
        contents.append(types.Content(role='user', parts=[
            types.Part(function_response=types.FunctionResponse(id=c.id, name=c.name, response=box.run(c.name, c.args or {}))) for c in calls]))
        if box.silent and len(calls) == 1:
            return None, "", None, None
    # 사람처럼, 바로 앞 글에 하는 말이면 답장으로 달지 않음. 그사이 다른 글이 올라왔을 때만 어느 글에 한 말인지 보이게 함
    newest = app.get_clean_chat_history(chat_id, 2, with_bots=True)
    return text, box.sources(), summary, box.point or event['message_id'] if box.point or any(m['message_id'] > event['message_id'] for m in newest) else None

def handle_talk(event):
    """ 작업 함수 진입점: 부른 글에 답하거나, 말할 틈이 나면 끼어들지 정하고 한마디 함 """
    chat_id, called = event['chat_id'], event['kind'] == 'call'
    if not token():
        return {'status': 'off'}
    summary = None
    try:
        cfg = app.get_chat_settings(chat_id, fresh=True)
        if called:
            me = asyncio.run(look_ready(chat_id))
            with typing(chat_id):
                text, extra, summary, reply_to = answer(event, cfg, me)
        else:
            if cfg['talk_join'] == 'call':
                return {'status': 'quiet'}
            wait_for_pause(chat_id, cfg)
            cfg = app.get_chat_settings(chat_id, fresh=True)  # 기다리는 사이에 바뀌었을 수 있음
            if cfg['talk_join'] == 'call':
                return {'status': 'quiet'}
            me = asyncio.run(name_only())
            (text, extra), reply_to = join_in(chat_id, cfg, me), None
        if text is None:
            return {'status': 'reacted' if called else 'quiet'}
        text = app.strip_tags(text.strip())[:TalkConfig.MAX_CHARS]
        if not text:
            raise ValueError("empty answer")
        sent = app.run_with_retry(lambda: say(chat_id, text, extra, reply_to), sending=True)
        app.save_message_to_db(chat_id, sent.message_id, me.first_name, text, sent.date,
                               media={'bot': 'talk', 'persona': cfg['talk_persona'], **({'reply_to': reply_to} if reply_to else {})})
    except Exception as e:
        print(f"Talk Error: {event['kind']}: {type(e).__name__}: {e}")
        app.alert_if_no_credit(e)
        if called and not isinstance(e, telegram.error.TelegramError):  # 끼어들려다 실패한 것은 조용히 넘어감
            app.run_with_retry(lambda: say(chat_id, "❌ Gemini 크레딧이 떨어져 대답하지 못했습니다. 봇 주인에게 알려 주세요." if getattr(e, 'code', None) == 402
                                           else "❌ 지금은 대답하지 못했습니다. 잠시 뒤 다시 불러 주세요.", reply_to=event['message_id']), sending=True)
        return {'status': 'failed'}
    finally:
        unmark(chat_id, "called" if called else "listening")
    if summary:
        asyncio.run(post_summary(chat_id, summary))
    return {'status': 'done'}

async def name_only():
    async with app.QuietBot(token=token()) as bot:
        return await who_am_i(bot)

def handle_notice(event):
    """ 작업 함수 진입점: 이미 들어가 있는 방에 바뀐 약관을 한 번 올리고, 그때부터 일기를 적게 함 """
    chat_id, state = event['chat_id'], memory.room(event['chat_id'])
    if not token() or not state or state.get('diary_from'):
        return {'status': 'skipped'}
    async def post():
        async with app.QuietBot(token=token()) as bot:
            await bot.send_message(chat_id=int(chat_id), text=TalkConfig.CHANGED, parse_mode='HTML')
    app.run_with_retry(post, sending=True)
    memory.update_room(chat_id, diary_from=memory.now())
    return {'status': 'done'}

def handle_memory(event):
    """ 작업 함수 진입점: 새로 올라온 대화를 읽고 장기 기억을 고침. 방을 정해 주지 않으면(새벽 5시) 모든 방을 읽고 일기도 적음 """
    if not token():
        return {'status': 'off'}
    if not event.get('chat_id'):
        jobs.mend()
    began, saved = time.monotonic(), 0
    for chat_id in [event['chat_id']] if event.get('chat_id') else memory.all_rooms():
        if time.monotonic() - began > 200:  # 남은 방은 다음에 가장 먼저 읽음
            break
        if not mark(chat_id, "memory", 290, only_if_free=True):
            continue
        try:
            cfg = app.get_chat_settings(chat_id, fresh=True)
            saved += memory.learn(chat_id, cfg)
            if not event.get('chat_id'):
                saved += memory.write_diary(chat_id, cfg)
        except Exception as e:
            print(f"Memory Error: {type(e).__name__}: {e}")
            app.alert_if_no_credit(e)
        finally:
            unmark(chat_id, "memory")
    return {'status': 'done', 'saved': saved}
