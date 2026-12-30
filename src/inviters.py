"""
두 봇(요약 봇, 대화 봇)을 방에 넣을 수 있는 사람. 요금은 봇 주인이 내므로, 주인과 주인이 허락한 사람만 넣을 수 있다.
주인이 대화 봇과의 1:1 방에서 /invite 를 치고, 텔레그램의 사람 고르기 화면에서 골라 더한다. 다른 사람에게는 이 기능이 보이지 않는다.
이미 들어가 있는 방에서는 나가지 않는다. 방에 새로 들어올 때만 확인한다.
"""
import asyncio
import time

import telegram
from boto3.dynamodb.conditions import Key
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, KeyboardButtonRequestUsers, ReplyKeyboardMarkup, ReplyKeyboardRemove

import app

PARTITION = 'TALK_INVITERS'  # 한 줄에 한 사람 (정렬 키 = 사람 번호)
PICK = 1                     # 사람 고르기 요청의 번호
LIMIT = 50                   # 허락할 수 있는 사람 수
MOVE_WAITS = (0, 1, 2)       # 방 번호가 바뀐 것인지 확인하는 간격(초)
INSIDE = ('member', 'administrator', 'restricted')

def owner_id():
    """ 실패 알림을 등록한 봇 주인. 1:1 방의 번호가 곧 그 사람의 번호. 등록하지 않았으면 None """
    owner = (app.table.get_item(Key={'chat_id': app.ALERT_PARTITION, 'timestamp': 'owner'}).get('Item') or {}).get('owner_chat_id')
    return int(owner) if owner else None

def people():
    """ 허락한 사람들 (이름 순서) """
    return sorted(app.table.query(KeyConditionExpression=Key('chat_id').eq(PARTITION), ConsistentRead=True).get('Items', []), key=lambda p: p['name'])

def may_invite(user_id):
    """ 이 사람이 봇을 방에 넣어도 되는지. 주인을 등록하지 않았으면 누구나 """
    owner = owner_id()
    return not owner or user_id == owner or bool(app.table.get_item(Key={'chat_id': PARTITION, 'timestamp': str(user_id)}, ConsistentRead=True).get('Item'))

def remember_move(new_chat_id):
    """ 보통 그룹이 슈퍼그룹으로 바뀌면 방 번호가 달라짐. 새 번호의 방에 봇이 처음 들어온 것처럼 보여도 나가지 않게 적어 둠 """
    app.table.put_item(Item={'chat_id': app.STATE_PARTITION, 'timestamp': f"{new_chat_id}:moved", 'message_id': 0, 'ttl': int(time.time()) + 24 * 60 * 60})

async def moved_here(chat_id):
    """ 쓰던 방의 번호가 바뀐 것인지. 두 소식이 거의 함께 와서 순서가 바뀔 수 있으므로 잠깐 기다려 봄 """
    for seconds in MOVE_WAITS:
        await asyncio.sleep(seconds)
        if app.table.get_item(Key={'chat_id': app.STATE_PARTITION, 'timestamp': f"{chat_id}:moved"}, ConsistentRead=True).get('Item'):
            return True
    return False

async def turn_away(bot, change):
    """ 봇이 방에 새로 들어왔는데 넣은 사람이 허락받지 않았으면, 까닭을 말하고 나감. 나갔으면 True """
    chat = change.chat
    if chat.type == 'private' or change.new_chat_member.status not in INSIDE or change.old_chat_member.status in INSIDE:
        return False
    if may_invite(change.from_user.id) or (chat.type == 'supergroup' and await moved_here(chat.id)):
        return False
    if chat.type != 'channel':  # 채널에서는 구독자 모두에게 가므로 말없이 나감
        try:
            await bot.send_message(chat_id=chat.id, text="이 봇은 봇 주인과 주인이 허락한 사람만 방에 넣을 수 있습니다. 방에서 나가겠습니다.")
        except telegram.error.TelegramError as e:  # 글을 쓸 수 없는 방이어도 나가기는 함
            print(f"Turn Away Error: {type(e).__name__}: {e}")
    await bot.leave_chat(chat_id=chat.id)
    return True

def label(person):
    return person['name'] + (f" (@{person['username']})" if person.get('username') else "")

def view():
    """ 허락한 사람 목록과 빼기 버튼 """
    found = people()
    if not found:
        return "지금은 나만 이 봇과 요약 봇을 방에 넣을 수 있습니다.", None
    return ("👥 이 봇과 요약 봇을 방에 넣을 수 있는 사람\n\n• 나\n" + "\n".join(f"• {label(p)}" for p in found) + "\n\n아래 버튼을 누르면 명단에서 뺍니다. 이미 봇이 들어가 있는 방은 그대로입니다.",
            InlineKeyboardMarkup([[InlineKeyboardButton(f"🗑 {p['name'][:40]}", callback_data=f"inv|{p['timestamp']}")] for p in found]))

async def handle_owner(bot, message):
    """ 주인이 1:1 방에서 보낸 글이면 처리하고 True. 주인이 아니거나 이 기능과 상관없는 글이면 False """
    owner, chat_id = owner_id(), message.chat.id
    if not owner or message.from_user.id != owner:
        return False
    if message.users_shared and message.users_shared.request_id == PICK:
        await add(bot, chat_id, owner, message.users_shared.users)
        return True
    if (message.text or "").split()[:1] != ["/invite"]:
        return False
    try:  # 명령 목록에 /invite 를 주인에게만 보임
        await bot.set_my_commands([("invite", "봇을 방에 넣을 수 있는 사람 관리")], scope=telegram.BotCommandScopeChat(chat_id))
    except telegram.error.TelegramError as e:
        print(f"Invite Command Error: {type(e).__name__}: {e}")
    text, buttons = view()
    if buttons:
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=buttons)
    pick = KeyboardButton("👤 사람 고르기", request_users=KeyboardButtonRequestUsers(PICK, user_is_bot=False, max_quantity=10, request_name=True, request_username=True))
    await bot.send_message(chat_id=chat_id, text=("" if buttons else text + "\n\n") + "더하려면 아래 [사람 고르기]를 눌러 주세요. 한 번에 10명까지 고를 수 있습니다.",
                           reply_markup=ReplyKeyboardMarkup([[pick]], resize_keyboard=True, one_time_keyboard=True))
    return True

async def add(bot, chat_id, owner, users):
    known, added = {p['timestamp'] for p in people()}, []
    for u in users:
        if u.user_id == owner or (str(u.user_id) not in known and len(known) >= LIMIT):
            continue
        person = {'name': " ".join(filter(None, (u.first_name, u.last_name))) or "이름 없음", 'username': u.username or ""}
        app.table.put_item(Item={'chat_id': PARTITION, 'timestamp': str(u.user_id), 'message_id': 0, **person})
        known.add(str(u.user_id))
        added.append(label(person))
    text = ("✅ 이제 이 봇과 요약 봇을 방에 넣을 수 있습니다: " + ", ".join(added) + "\n\n그 사람에게는 알림이 가지 않으니 직접 알려 주세요. 명단을 보거나 빼려면 /invite 를 쳐 주세요." if added
            else f"더한 사람이 없습니다. 나는 이미 넣을 수 있고, 명단에는 {LIMIT}명까지 둘 수 있습니다.")
    await bot.send_message(chat_id=chat_id, text=text, reply_markup=ReplyKeyboardRemove())

async def press(bot, query, user_id):
    """ 명단의 빼기 버튼. 주인이 누른 것만 받음 """
    if query.from_user.id != owner_id():
        return
    app.table.delete_item(Key={'chat_id': PARTITION, 'timestamp': user_id})
    await bot.answer_callback_query(callback_query_id=query.id, text="명단에서 뺐습니다.")
    if query.message:
        text, buttons = view()
        await bot.edit_message_text(chat_id=query.message.chat.id, message_id=query.message.message_id, text=text, reply_markup=buttons)
