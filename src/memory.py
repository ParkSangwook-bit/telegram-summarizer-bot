"""
대화 봇의 장기 기억. 방마다 한 파티션(MEMORY#방번호)에 기억을 하나씩 따로 두고, 지울 때까지 남긴다.
(단기 기억은 따로 두지 않는다. 7일 동안 남는 대화 원문을 그대로 읽는다)

모델은 고칠 것을 제안만 하고, 저장은 여기서 확인한 뒤에 한다.
- 근거가 된 글이 실제로 있고, 모델이 옮긴 말이 그 글에 그대로 있어야 한다.
- 사람에 대한 기억은 그 글을 쓴 본인의 것으로만 적고, 본인만 고친다. 방 모두의 일은 누구나 고친다.
- 고치면 앞의 내용은 옛 기록으로 옮긴다. 그래서 지금 값은 늘 하나이고, 전에 무엇이었는지도 안다.
- 더 나중에 한 말로 이미 고쳤으면 앞선 말로 되돌리지 않는다.

줄의 이름(정렬 키): now#주인#번호 = 지금 값, old#주인#번호#판 = 옛 기록, gone#주인 = 잊어 달라고 한 때
"""
import html
import json
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from google.genai import types

import app
from settings import AIConfig, MemoryConfig

KST = timezone(timedelta(hours=9))
ROOM = 'room'                 # 방 모두의 일
ROOMS_PARTITION = 'TALK_ROOMS'  # 대화 봇이 있는 방과, 어디까지 읽고 적었는지

now = lambda: datetime.now(KST).isoformat()
part = lambda chat_id: f"MEMORY#{chat_id}"
same = lambda s: re.sub(r"\s+", " ", s or "").strip()

# ===============================================================
# 읽기
# ===============================================================

def rows(chat_id, prefix):
    found, start = [], None
    while True:
        page = app.table.query(KeyConditionExpression=Key('chat_id').eq(part(chat_id)) & Key('timestamp').begins_with(prefix),
                               ConsistentRead=True, **({'ExclusiveStartKey': start} if start else {}))
        found += page.get('Items', [])
        start = page.get('LastEvaluatedKey')
        if not start:
            return found

def live(chat_id, owner=None):
    """ 지금 기억하는 것 (오래된 것부터) """
    return sorted(rows(chat_id, f"now#{owner}#" if owner else "now#"), key=lambda r: r['said_at'])

def past(chat_id, owner=None):
    """ 고치기 전의 옛 기록 """
    return sorted(rows(chat_id, f"old#{owner}#" if owner else "old#"), key=lambda r: r['said_at'])

def as_xml(items, names=None):
    """ 모델에게 보일 모양. names는 {사람 번호: 요즘 쓰는 이름} """
    names, people = names or {}, {}
    for r in items:
        people.setdefault(r['owner_id'], []).append(r)
    xml = "<memory>\n"
    for owner, facts in people.items():
        name = names.get(owner) or facts[-1].get('owner_name') or "?"
        xml += "<room>\n" if owner == ROOM else f'<person u="{html.escape(name)}">\n'
        xml += "".join(f'<m id="{r["fact_id"]}" since="{r["said_at"][:10]}">{html.escape(r["fact"])}</m>\n' for r in facts)
        xml += "</room>\n" if owner == ROOM else "</person>\n"
    return xml + "</memory>"

def about(chat_id, history, excluded=()):
    """ 최근 글에 나온 사람들과 방 모두의 일에 대한 기억 """
    names = {str(m['user_id']): m['user_name'] for m in history if m.get('user_id') is not None and not m.get('bot')}
    return as_xml([r for r in live(chat_id) if r['owner_id'] == ROOM or (r['owner_id'] in names and int(r['owner_id']) not in excluded)], names)

def search(chat_id, words="", old=False, excluded=()):
    """ 낱말이나 이름으로 찾음. old면 옛 기록까지 """
    keys = [w for w in same(words).lower().split() if w]
    hit = lambda r: (r['owner_id'] == ROOM or int(r['owner_id']) not in excluded) and (not keys or any(k in f"{r.get('owner_name', '')} {r['fact']}".lower() for k in keys))
    show = lambda r: {'id': r['fact_id'], 'about': "the room" if r['owner_id'] == ROOM else r.get('owner_name'), 'fact': r['fact'], 'said_on': r['said_at'][:10]}
    result = {'current': [show(r) for r in live(chat_id) if hit(r)][-MemoryConfig.SEARCH_LIMIT:]}
    if old:
        result['no_longer_true'] = [{**show(r), 'until': r['ended_at'][:10]} for r in past(chat_id) if hit(r)][-MemoryConfig.SEARCH_LIMIT:]
    return result

# ===============================================================
# 고치기
# ===============================================================

def put(item, condition):
    """ 조건이 맞을 때만 씀. 그사이 바뀌었으면 False """
    try:
        app.table.put_item(Item=item, ConditionExpression=condition)
        return True
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return False

def words_of(message):
    """ 그 사람이 직접 한 말 (음성은 받아쓴 것까지). 전달한 글은 남의 말이라 뺌 """
    if message.get('forward_from') or message.get('bot') or not message.get('user_id') or int(message['user_id']) <= 0:
        return ""
    return same(message['message'] + (" " + message.get('media_text', '') if message.get('media_type') == 'voice' else ""))

def find_source(change, messages, speaker=None):
    """ 모델이 옮긴 말이 그대로 들어 있는 글. speaker를 주면 그 사람의 글 가운데 가장 나중 것 """
    quote = same(change.get('quote'))
    for m in reversed(messages):
        wanted = int(m.get('user_id') or 0) == speaker if speaker else str(m.get('message_id')) == str(change.get('source'))
        if quote and wanted and quote in words_of(m):
            return m
    return None

def apply(chat_id, change, messages, blocked=(), speaker=None):
    """
    args:
        change (dict): action(add·change·end·forget), id, scope(speaker·room·other_person), text, quote, source
        messages (list): 근거로 삼을 수 있는 글
        blocked (set): 기억하지 말라고 한 사람들
        speaker (int): 봇을 불러 시켰을 때 그 사람. 이때는 그 사람의 글만 근거가 됨
    returns:
        {'saved': bool, 'why': ..., 'before': ..., 'now': ...}
    """
    no = lambda why, **more: {'saved': False, 'why': why, **more}
    action, text = change.get('action'), app.clip(same(change.get('text')), MemoryConfig.FACT_LENGTH)
    source = find_source(change, messages, speaker)
    if not source:
        return no("quote_not_found")
    if action not in ('add', 'change', 'end') and not (action == 'forget' and speaker):
        return no("unknown_action")
    if change.get('scope') == 'other_person':
        return no("only_that_person_can_change_it")
    who, when = int(source['user_id']), source.get('edited_at') or source['timestamp']
    if who in blocked:
        return no("this_person_asked_not_to_be_remembered")
    if action in ('add', 'change') and not text:
        return no("empty_text")
    if not speaker and text and re.search(MemoryConfig.CONTACT, text):  # 연락처는 저절로 적지 않음
        return no("contact_details")
    if action == 'add':
        return add(chat_id, ROOM if change.get('scope') == ROOM else str(who), source, who, text, when)

    for _ in range(3):  # 그사이 다른 곳에서 고쳤으면 다시 읽고 처음부터 확인함
        known = live(chat_id) + (past(chat_id) if action == 'forget' else [])
        row = next((r for r in known if r['fact_id'] == str(change.get('id'))), None)
        if not row:
            return no("no_such_id")
        if row['owner_id'] not in (ROOM, str(who)):
            return no("only_that_person_can_change_it", person=row.get('owner_name'), now=row['fact'])
        if action == 'forget':
            erase_one(chat_id, row['owner_id'], row['fact_id'])
            return {'saved': True, 'forgot': row['fact']}
        if when < row['said_at']:
            return no("something_newer_was_said", now=row['fact'])
        if action == 'change' and same(row['fact']) == text:
            return {'saved': True, 'now': text}
        version, old_key = int(row['version']), f"old#{row['owner_id']}#{row['fact_id']}#{int(row['version']):05d}"
        # 옛 기록을 먼저 남김. 같은 판은 같은 자리에 쓰이므로 두 번 해도 한 줄이다
        app.table.put_item(Item={**row, 'timestamp': old_key, 'ended_at': when, 'ended_by': int(source['message_id'])})
        if action == 'end':
            done = remove(chat_id, row, version)
        else:
            done = put({**row, 'fact': text, 'version': version + 1, 'said_at': when, 'said_by': who, 'source': int(source['message_id']),
                        'owner_name': row['owner_name'] if row['owner_id'] == ROOM else source['user_name']}, Attr('version').eq(version))
        if done:
            return {'saved': True, 'before': row['fact'], **({'now': text} if action == 'change' else {})}
        if not any(r['fact_id'] == row['fact_id'] for r in live(chat_id)):  # 그사이 지웠으면 옛 기록도 남기지 않음
            app.table.delete_item(Key={'chat_id': part(chat_id), 'timestamp': old_key})
    return no("try_again")

def remove(chat_id, row, version):
    try:
        app.table.delete_item(Key={'chat_id': part(chat_id), 'timestamp': row['timestamp']}, ConditionExpression=Attr('version').eq(version))
        return True
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return False

def forgotten_at(chat_id, owner):
    return (app.table.get_item(Key={'chat_id': part(chat_id), 'timestamp': f"gone#{owner}"}, ConsistentRead=True).get('Item') or {}).get('at', "")

def add(chat_id, owner, source, who, text, when):
    mine = live(chat_id, owner)
    known = next((r for r in mine if same(r['fact']) == text), None)
    if known:
        return {'saved': True, 'now': text, 'already_known': True}
    if len(mine) >= (MemoryConfig.ROOM_LIMIT if owner == ROOM else MemoryConfig.PERSON_LIMIT):
        return {'saved': False, 'why': "memory_is_full_change_or_end_another_one"}
    if when <= forgotten_at(chat_id, owner):  # 잊어 달라고 하기 전에 한 말로 되살리지 않음
        return {'saved': False, 'why': "said_before_they_asked_to_forget"}
    fact_id = secrets.token_hex(3)
    key = f"now#{owner}#{fact_id}"
    put({'chat_id': part(chat_id), 'timestamp': key, 'message_id': 0, 'fact_id': fact_id, 'owner_id': owner, 'version': 1, 'fact': text, 'said_at': when,
         'owner_name': "방" if owner == ROOM else source['user_name'], 'said_by': who, 'source': int(source['message_id'])}, Attr('chat_id').not_exists())
    if when <= forgotten_at(chat_id, owner):  # 적는 사이에 잊어 달라고 했으면 거둠
        app.table.delete_item(Key={'chat_id': part(chat_id), 'timestamp': key})
        return {'saved': False, 'why': "said_before_they_asked_to_forget"}
    return {'saved': True, 'now': text}

# ===============================================================
# 지우기
# ===============================================================

def delete_rows(chat_id, *prefixes):
    keys = [r['timestamp'] for prefix in prefixes for r in rows(chat_id, prefix)]
    with app.table.batch_writer() as batch:
        for key in keys:
            batch.delete_item(Key={'chat_id': part(chat_id), 'timestamp': key})
    return len(keys)

def remember_forgetting(chat_id, owner):
    """ 잊어 달라고 한 때를 남김 (내용은 남기지 않음). 대화 원문이 7일 남으므로 그보다 하루 길게 """
    app.table.put_item(Item={'chat_id': part(chat_id), 'timestamp': f"gone#{owner}", 'message_id': 0, 'at': now(), 'ttl': int(time.time()) + 8 * 24 * 60 * 60})

def erase_one(chat_id, owner, fact_id):
    """ 하나를 옛 기록까지 지움 """
    remember_forgetting(chat_id, owner)
    delete_rows(chat_id, f"now#{owner}#{fact_id}", f"old#{owner}#{fact_id}#")

def erase_person(chat_id, user_id):
    """ 그 사람의 기억을 옛 기록까지 모두 지움. 지운 '지금 값'의 수 """
    remember_forgetting(chat_id, user_id)
    count = delete_rows(chat_id, f"now#{user_id}#")
    delete_rows(chat_id, f"old#{user_id}#")
    return count

def erase_room(chat_id):
    """ 봇이 방에서 나갔을 때: 방의 기억을 모두 지움 """
    app.table.delete_item(Key={'chat_id': ROOMS_PARTITION, 'timestamp': str(chat_id)})
    delete_rows(chat_id, "")

def move_room(old_id, new_id):
    """ 그룹이 슈퍼그룹으로 바뀌면 방 번호가 달라짐 -> 기억을 새 번호로 옮김 """
    for r in rows(old_id, ""):
        app.table.put_item(Item={**r, 'chat_id': part(new_id)})
    enter_room(new_id)
    erase_room(old_id)

# ===============================================================
# 대화를 읽고 저절로 적기
# ===============================================================

def enter_room(chat_id):
    """ 봇이 방에 들어온 때를 적음. 그전의 글은 기억에 쓰지 않음 """
    put({'chat_id': ROOMS_PARTITION, 'timestamp': str(chat_id), 'message_id': 0, 'read_until': now(), 'unread': 0}, Attr('chat_id').not_exists())

def room(chat_id):
    return app.table.get_item(Key={'chat_id': ROOMS_PARTITION, 'timestamp': str(chat_id)}, ConsistentRead=True).get('Item')

def all_rooms():
    """ 오래 읽지 않은 방부터 """
    page = app.table.query(KeyConditionExpression=Key('chat_id').eq(ROOMS_PARTITION))
    return [r['timestamp'] for r in sorted(page.get('Items', []), key=lambda r: r['read_until'])]

def count_message(chat_id):
    """ 사람 글을 하나 셈. 읽을 만큼 쌓였으면 True """
    try:
        done = app.table.update_item(Key={'chat_id': ROOMS_PARTITION, 'timestamp': str(chat_id)}, UpdateExpression='ADD unread :one',
                                     ExpressionAttributeValues={':one': 1}, ConditionExpression='attribute_exists(chat_id)', ReturnValues='UPDATED_NEW')
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        enter_room(chat_id)  # 들어온 때를 놓쳤으면 지금부터
        return False
    return int(done['Attributes']['unread']) % MemoryConfig.READ_EVERY == 0

CHANGES = types.Schema(type='ARRAY', items=types.Schema(type='OBJECT', required=['action', 'scope', 'source', 'quote'], properties={
    'action': types.Schema(type='STRING', enum=['add', 'change', 'end']),
    'id': types.Schema(type='STRING', description="The id of the memory to change or end"),
    'scope': types.Schema(type='STRING', enum=['speaker', 'room', 'other_person']),
    'text': types.Schema(type='STRING'),
    'source': types.Schema(type='INTEGER', description="n of the message that says it"),
    'quote': types.Schema(type='STRING', description="Words copied exactly from that message"),
}))

def learn(chat_id, cfg):
    """ 지난번 뒤로 올라온 글을 읽고 기억을 고침. 모델이 실패하면 예외가 나고, 읽은 자리는 그대로라 다음에 다시 읽음 """
    state = room(chat_id)
    if not state:
        return 0
    blocked, saved = cfg['excluded_ids'] | cfg['no_memory_ids'], 0
    history = [m for m in app.get_clean_chat_history(chat_id, MemoryConfig.READ_LIMIT, with_bots=True) if not app.wrote(m, blocked) and m.get('bot') != 'summary']
    said = lambda m: m.get('edited_at') or m['timestamp']
    history.sort(key=said)  # 고친 글은 고친 때에 한 말로 봄
    first = next((i for i, m in enumerate(history) if said(m) > state['read_until']), len(history))
    for start in range(first, len(history), MemoryConfig.CHUNK):
        before, fresh = history[max(0, start - MemoryConfig.CONTEXT):start], history[start:start + MemoryConfig.CHUNK]
        if any(words_of(m) for m in fresh):
            shown = app.attach_media_text(before + fresh, cfg['media'])
            response = app.client.models.generate_content(
                model=MemoryConfig.MODEL_NAME,
                contents=[f"{about(chat_id, before + fresh, blocked)}\n\n{app.format_messages_to_xml(shown, number=lambda m: not m.get('bot'))}\n\n"
                          f"<read_from n=\"{fresh[0]['message_id']}\"/>"],
                config=types.GenerateContentConfig(
                    system_instruction=MemoryConfig.LEARN,
                    thinking_config=types.ThinkingConfig(thinking_level=AIConfig.THINKING_LEVEL),
                    safety_settings=AIConfig.SAFETY_SETTINGS,
                    http_options=types.HttpOptions(timeout=MemoryConfig.TIMEOUT_MS),
                    response_mime_type="application/json",
                    response_schema=CHANGES,
                ),
            )
            app.log_model_verdict("memory", response)
            try:
                changes = [c for c in json.loads(response.text or "[]") if isinstance(c, dict)]
            except ValueError:
                print("Memory: unreadable answer, skipped")
                changes = []
            order = {str(m['message_id']): i for i, m in enumerate(fresh)}
            changes.sort(key=lambda c: order.get(str(c.get('source')), -1))  # 말한 차례대로 -> 마지막에 한 말이 남음
            results = [apply(chat_id, c, fresh, blocked) for c in changes]
            saved += sum(r['saved'] for r in results)
            print(f"Memory: read={len(fresh)} proposed={len(results)} saved={sum(r['saved'] for r in results)} refused={sorted(r['why'] for r in results if not r['saved'])}")
        until = said(fresh[-1])
        try:
            app.table.update_item(Key={'chat_id': ROOMS_PARTITION, 'timestamp': str(chat_id)}, UpdateExpression='SET read_until = :until',
                                  ExpressionAttributeValues={':until': until}, ConditionExpression='attribute_exists(chat_id)')
        except ClientError as e:
            if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
                raise
            erase_room(chat_id)  # 읽는 사이에 봇이 방에서 나갔음 -> 방금 적은 것까지 지움
            return 0
    return saved
