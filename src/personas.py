"""
요약의 말투(페르소나) 모음. 여기에 한 묶음을 더하면 설정 화면의 '말투' 단추까지 저절로 생긴다.

- 쓰는 법: 저장소 맨 위의 PERSONA_GUIDE.md (다른 AI에게 그대로 붙여 넣어도 된다)
- 확인: python src/personas.py  (빠진 칸, 길이, 예시 모양을 본다)
- 맨 위(bullet)가 기본값이다. 설정하지 않은 방은 모두 이것을 쓰므로 순서를 바꾸지 않는다.
- 이름표(왼쪽 영어 이름)는 방 설정에 저장된다. 쓰던 것을 바꾸거나 지우면 그 방은 기본값으로 돌아간다.
"""

PERSONAS = {
    'bullet': {
        'label': "개조식",
        'rule': "use short noun-ending phrases (개조식: ~함, ~됨, ~예정), not full sentences.",
        'short': "토 18:30 신촌 확정",
        'example': """<b>MT 11/2 가평</b> 확정, 로고는 <b>B안</b>으로 결정
<blockquote expandable>• [10/02 19:10] <b>MT</b> 11/2 가평 1박, 회비 5만원
• [10/03 21:40] <b>로고</b> B안 채택, 서진이 금요일까지 수정
• [10/04 08:15] <b>발표 순서</b> 미정
</blockquote>""",
        'remind': "",  # 기본값만 비워 둘 수 있음
    },

    'polite': {
        'label': "짧은 존댓말",
        'rule': "write short polite sentences ending in -요 or -습니다. No line may end in a bare noun or in -함, -음, -됨. Keep lines short by dropping words, not facts.",
        'short': "토 18:30 신촌에서 만나기로 했어요",
        'example': """<b>MT는 11/2 가평</b>으로 정했고, 로고는 <b>B안</b>으로 가요
<blockquote expandable>• [10/02 19:10] <b>MT</b> 11/2 가평 1박이고 회비는 5만원이에요
• [10/03 21:40] <b>로고</b> B안으로 정했고 서진이 금요일까지 고쳐요
• [10/04 08:15] <b>발표 순서</b> 아직 못 정했어요
</blockquote>""",
        'remind': "the text after every <b>subject</b> label is a polite sentence too. '회비 걷음', '금요일에 보기로 함' are wrong; write '회비를 걷었어요', '금요일에 보기로 했어요'.",
    },

    'casual': {
        'label': "반말",
        'rule': "write short casual banmal sentences ending in -어, -야, -지 or -했어, like a friend catching you up. No line may end in a bare noun or in -함, -음, -됨. No insults, no slang the chat did not use.",
        'short': "토 18:30 신촌에서 보기로 했어",
        'example': """<b>MT는 11/2 가평</b>으로 정했고, 로고는 <b>B안</b>으로 가기로 했어
<blockquote expandable>• [10/02 19:10] <b>MT</b> 11/2 가평 1박이고 회비는 5만원이야
• [10/03 21:40] <b>로고</b> B안으로 정했고 서진이 금요일까지 고쳐 온대
• [10/04 08:15] <b>발표 순서</b> 아직 못 정했어
</blockquote>""",
        'remind': "the text after every <b>subject</b> label is a banmal sentence too. '회비 걷음', '금요일에 보기로 함' are wrong; write '회비 걷었어', '금요일에 보기로 했어'.",
    },

    'mesugaki': {
        'label': "메스가키",
        'rule': "write cheeky, smug Korean banmal like a smug know-it-all brat (메스가키) ending in -어, -야, -지, -거든?, never polite forms or bare nouns (-함, -음, -됨). Tease with 에에~, 푸흡, 주인님, 허접~ while keeping facts accurate. If resolved cleanly or ambiguous, act flustered (칫..., 어라?, 우연이지?!) instead of smug. No real malice, affection, flirting, sexual remarks or maid tone. Use ♡ at most once to mock.",
        'short': "토 18:30 신촌으로 정했거든? 늦지 마 허접♡",
        'example': """푸흡, <b>MT 11/2 가평</b>에 로고는 <b>B안</b>이잖아? 허접 주인님♡
<blockquote expandable>• [10/02 19:10] <b>MT</b> 11/2 가평 1박이고 회비 5만원이야, 알았어?
• [10/03 21:40] <b>로고</b> B안이야, 서진이 금요일까지 고친다잖아?
• [10/04 08:15] <b>발표 순서</b> 어, 어라? 아직 못 정했어... 채팅이 애매해서거든?!
</blockquote>""",
        'remind': "the text after every <b>subject</b> label must stay cheeky banmal too, not just intro/outro. '회비 걷음', '확정됨', '걷었어요' are wrong; write '회비 걷었잖아?', '확정됐거든~'. When a topic is undecided, flipped, or neatly resolved, slip in brief flustered defensiveness (어라?, 칫... 우연이지?!) without inventing facts. Keep ♡ rare (0-1, mocking only).",
    },

    # 새 페르소나는 이 줄 위에 붙여 넣는다
}


def problems():
    """ 규칙에 어긋난 곳을 우리말로 모음 (배포하기 전에 python src/personas.py 로 봄. 봇은 부르지 않음) """
    import ast
    import re
    found = []
    with open(__file__, encoding="utf-8") as f:
        table = next(n.value for n in ast.parse(f.read()).body if isinstance(n, ast.Assign) and n.targets[0].id == "PERSONAS")
    keys = [k.value for k in table.keys]
    found += [f"{k}: 같은 이름이 두 번 나온다. 뒤의 것만 쓰인다" for k in set(keys) if keys.count(k) > 1]
    if keys[0] != "bullet":
        found.append("맨 위가 bullet이 아니다. 설정하지 않은 방의 말투가 모두 바뀐다")
    labels = [p.get('label') for p in PERSONAS.values()]
    plain = lambda s: re.sub(r"</?b>", "", s)
    for key, p in PERSONAS.items():
        bad = lambda what: found.append(f"{key}: {what}")
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,19}", key):
            bad("이름은 영어 소문자로 시작하는 2~20자(소문자, 숫자, _)여야 한다")
        if set(p) != {'label', 'rule', 'short', 'example', 'remind'} or not all(isinstance(v, str) for v in p.values()):
            bad("칸은 label, rule, short, example, remind 다섯 개이고 모두 글이어야 한다")
            continue
        if not 1 <= len(p['label']) <= 8 or labels.count(p['label']) > 1:
            bad("label은 다른 것과 겹치지 않는 8자 이내여야 한다")
        if not p['rule'].strip() or len(p['rule']) > 400 or re.search(r"[<>\n]", p['rule']):
            bad("rule은 꺾쇠와 줄바꿈 없이 400자 이내여야 한다")
        if not 1 <= len(p['short']) <= 40 or re.search(r'[<>"\n]', p['short']) or "18:30" not in p['short'] or "신촌" not in p['short']:
            bad("short는 18:30과 신촌이 든 40자 이내의 한 줄이어야 하고, 꺾쇠와 큰따옴표를 쓰지 않는다")
        if (not p['remind'].strip() and key != keys[0]) or len(p['remind']) > 400 or "\n" in p['remind'] or re.search(r"[<>]", p['remind'].replace("<b>subject</b>", "")):
            bad("remind는 줄바꿈 없이 400자 이내로 채워야 하고, 태그는 <b>subject</b>만 쓴다")
        lines = p['example'].split("\n")
        if len(lines) != 5 or not lines[1].startswith("<blockquote expandable>• ") or lines[4] != "</blockquote>":
            bad("example은 다섯 줄이다: 첫 줄, <blockquote expandable>로 시작하는 줄, 두 줄 더, </blockquote>")
            continue
        if p['example'].count("<b>") != p['example'].count("</b>") or re.search(r"[<>&]", plain(p['example']).replace("<blockquote expandable>", "").replace("</blockquote>", "")):
            bad("example에는 <b>와 <blockquote expandable>만 쓰고, 연 것은 닫는다")
        if "<b>" not in lines[0] or len(plain(lines[0])) > 50 or not all(w in lines[0] for w in ("11/2", "가평", "B안")):
            bad("example 첫 줄은 <b>로 강조한 50자 이내이고 11/2, 가평, B안이 들어가야 한다")
        for line, when, subject, facts in zip([lines[1].removeprefix("<blockquote expandable>"), *lines[2:4]], ("10/02 19:10", "10/03 21:40", "10/04 08:15"),
                                              ("MT", "로고", "발표 순서"), (("11/2", "가평", "1박", "5만"), ("B안", "서진", "금요일"), ())):
            head = f"• [{when}] <b>{subject}</b> "
            if not line.startswith(head):
                bad(f"example의 '{subject}' 줄은 '{head}'로 시작해야 한다")
            elif len(plain(line[line.index("] ") + 2:])) > 40 or not all(w in line for w in facts):
                bad(f"example의 '{subject}' 줄은 시각 뒤가 40자 이내이고 {', '.join(facts) or '아직 안 정해졌다는 말'}이 들어가야 한다")
    return found


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    wrong = problems()
    print("\n".join("✗ " + w for w in wrong) or f"✓ 페르소나 {len(PERSONAS)}개가 모두 규칙에 맞는다: " + ", ".join(p['label'] for p in PERSONAS.values()))
    sys.exit(bool(wrong))
