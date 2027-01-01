import json
import os
import re
import threading
import chess
import chess.engine

ENGINE_PATH = "/usr/games/stockfish"
STATE_FILE = "/tmp/games.json"
_STATE_LOCK = threading.Lock()

NATO_TO_FILE = {
    "a": "a", "alpha": "a", "alfa": "a", "ay": "a",
    "b": "b", "bravo": "b", "bee": "b",
    "c": "c", "charlie": "c", "see": "c", "sea": "c",
    "d": "d", "delta": "d", "dee": "d",
    "e": "e", "echo": "e", "ee": "e",
    "f": "f", "foxtrot": "f", "ef": "f",
    "g": "g", "golf": "g", "gee": "g",
    "h": "h", "hotel": "h", "aitch": "h",
}
FILE_TO_NATO = {
    "a": "alpha", "b": "bravo", "c": "charlie", "d": "delta",
    "e": "echo", "f": "foxtrot", "g": "golf", "h": "hotel",
}
WORD_TO_RANK = {
    "1": "1", "one": "1", "won": "1",
    "2": "2", "two": "2", "to": "2", "too": "2",
    "3": "3", "three": "3",
    "4": "4", "four": "4", "for": "4",
    "5": "5", "five": "5",
    "6": "6", "six": "6",
    "7": "7", "seven": "7",
    "8": "8", "eight": "8", "ate": "8",
}
PROMO_MAP = {
    "q": "q", "queen": "q", "r": "r", "rook": "r", "castle": "r",
    "b": "b", "bishop": "b", "n": "n", "knight": "n", "horse": "n",
}
PIECE_WORDS = {
    "knight": "N", "horse": "N", "bishop": "B",
    "rook": "R", "queen": "Q", "king": "K",
}
PIECE_NAMES = {
    chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
    chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king",
}

def load_all():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def load_state(hi):
    uid = hi.request_envelope.context.system.user.user_id
    with _STATE_LOCK:
        return load_all().setdefault(
            uid,
            {
                "history": [],
                "strength_mode": "level",
                "skill_level": 4,
                "elo": 1500,
                "user_color": "white",
            },
        )

def save_state(hi, attrs):
    uid = hi.request_envelope.context.system.user.user_id
    with _STATE_LOCK:
        data = load_all()
        data[uid] = attrs
        tmp = f"{STATE_FILE}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, STATE_FILE)

def parse_file(raw):
    parts = (raw or "").strip().lower().split()
    return NATO_TO_FILE.get(re.sub(r"[^a-z]", "", parts[0])) if parts else None

def parse_rank(raw):
    parts = str(raw or "").strip().lower().split()
    return WORD_TO_RANK.get(parts[0]) if parts else None

def parse_promo(raw):
    parts = (raw or "").strip().lower().split()
    return PROMO_MAP.get(re.sub(r"[^a-z]", "", parts[0])) if parts else None

def speak_square(sq):
    n = chess.square_name(sq)
    return f"{FILE_TO_NATO[n[0]]} {n[1]}"

def describe_move(b, m):
    if b.is_kingside_castling(m):
        return "castles kingside"
    if b.is_queenside_castling(m):
        return "castles queenside"
    p = PIECE_NAMES[b.piece_at(m.from_square).piece_type]
    act = "takes on" if b.is_capture(m) else "to"
    out = f"{p} {speak_square(m.from_square)} {act} {speak_square(m.to_square)}"
    if b.is_en_passant(m):
        out += " en passant"
    if m.promotion:
        out += f" promoting to {PIECE_NAMES[m.promotion]}"
    return out

def rebuild_board(history):
    b = chess.Board()
    for u in history:
        b.push_uci(u)
    return b

def strength_label(a):
    if a.get("strength_mode") == "elo":
        return f"rating {a['elo']}"
    lvl = a.get("skill_level", 4)
    return "level 20, full strength" if lvl == 20 else f"level {lvl}"

def engine_move(board, attrs):
    with chess.engine.SimpleEngine.popen_uci(ENGINE_PATH) as eng:
        if attrs.get("strength_mode") == "elo":
            eng.configure({
                "UCI_LimitStrength": True,
                "UCI_Elo": max(1320, min(3190, int(attrs["elo"]))),
            })
        else:
            eng.configure({
                "UCI_LimitStrength": False,
                "Skill Level": max(0, min(20, int(attrs["skill_level"]))),
            })
        return eng.play(board, chess.engine.Limit(time=1.1)).move

def parse_freeform(board, raw):
    raw_toks = re.sub(r"[^a-z0-9\s]", " ", (raw or "").lower()).split()
    skip = {"on", "takes", "x", "move"}
    toks = []
    for t in raw_toks:
        if t in skip:
            continue
        if t == "to" and not (toks and toks[-1] in NATO_TO_FILE):
            continue
        toks.append(t)

    joined = " ".join(toks)
    k_uci = "e1g1" if board.turn == chess.WHITE else "e8g8"
    q_uci = "e1c1" if board.turn == chess.WHITE else "e8c8"
    if "queenside" in joined or "long" in joined:
        c = chess.Move.from_uci(q_uci)
        return c if c in board.legal_moves else None
    if "kingside" in joined or "short" in joined:
        c = chess.Move.from_uci(k_uci)
        return c if c in board.legal_moves else None
    if "castle" in joined:
        for uci in (k_uci, q_uci):
            c = chess.Move.from_uci(uci)
            if c in board.legal_moves:
                return c
        return None

    sqs, i = [], 0
    while i < len(toks):
        m = re.fullmatch(r"([a-h])([1-8])", toks[i])
        if m:
            sqs.append(m.group(1) + m.group(2))
            i += 1
            continue
        f = NATO_TO_FILE.get(toks[i])
        r = WORD_TO_RANK.get(toks[i + 1]) if i + 1 < len(toks) else None
        if f and r:
            sqs.append(f + r)
            i += 2
            continue
        i += 1

    if len(sqs) >= 2:
        for suf in ("", "q"):
            c = chess.Move.from_uci(sqs[0] + sqs[1] + suf)
            if c in board.legal_moves:
                return c
    elif len(sqs) == 1:
        pl = next((PIECE_WORDS[t] for t in toks if t in PIECE_WORDS), "")
        for pat in (f"{pl}{sqs[0]}", f"{pl}x{sqs[0]}"):
            try:
                return board.parse_san(pat)
            except ValueError:
                pass
    return None
