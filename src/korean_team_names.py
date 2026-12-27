"""How articles name each Korean basketball and volleyball team, keyed by its name on the proto slip."""

TEAMS = {
    "KBL": {"원주DB": "DB", "창원LG": "LG", "안양정관": "정관장", "KT소닉붐": "KT|소닉붐", "한국가스": "가스공사",
            "울산모비": "모비스", "부산KCC": "KCC", "서울SK": "SK", "서울삼성": "삼성", "고양소노": "소노"},
    "WKBL": {"KB스타즈": "KB", "삼성생명": "삼성생명", "신한은행": "신한", "우리은행": "우리은행",
             "하나은행": "하나", "BNK썸": "BNK"},
    "KOVO남": {"현대캐피": "현대캐피탈", "KB손보": "KB손", "OK저축": "OK", "한국전력": "한국전력|한전",
              "삼성화재": "삼성화재", "대한항공": "대한항공", "우리카드": "우리카드"},
    "KOVO여": {"도로공사": "도로공사", "현대건설": "현대건설", "대전정관": "정관장", "흥국생명": "흥국",
              "IBK기업": "기업은행|IBK", "GS칼텍스": "GS", "SOOP": "SOOP"},
}


def names(game):
    aliases = TEAMS[game["league"]]
    return [aliases.get(game[side]) for side in ("home", "away")]
