import json
import os
import re
import threading

import chess
import chess.engine


ENGINE_PATH = "/usr/games/stockfish"
STATE_FILE = "/tmp/games.json"

_STATE_LOCK = threading.Lock()


# ============================================================
# CHESS FILE RECOGNITION
# ============================================================

NATO_TO_FILE = {
    "a": "a",
    "alpha": "a",
    "alfa": "a",
    "ay": "a",

    "b": "b",
    "bravo": "b",
    "bee": "b",

    "c": "c",
    "charlie": "c",
    "see": "c",
    "sea": "c",

    "d": "d",
    "delta": "d",
    "dee": "d",

    "e": "e",
    "echo": "e",
    "ee": "e",

    "f": "f",
    "foxtrot": "f",
    "ef": "f",

    "g": "g",
    "golf": "g",
    "gee": "g",

    "h": "h",
    "hotel": "h",
    "aitch": "h",
}


# Kept for compatibility with app.py.
FILE_TO_NATO = {
    "a": "alpha",
    "b": "bravo",
    "c": "charlie",
    "d": "delta",
    "e": "echo",
    "f": "foxtrot",
    "g": "golf",
    "h": "hotel",
}


WORD_TO_RANK = {
    "1": "1",
    "one": "1",
    "won": "1",

    "2": "2",
    "two": "2",
    "to": "2",
    "too": "2",

    "3": "3",
    "three": "3",

    "4": "4",
    "four": "4",
    "for": "4",

    "5": "5",
    "five": "5",

    "6": "6",
    "six": "6",

    "7": "7",
    "seven": "7",

    "8": "8",
    "eight": "8",
    "ate": "8",
}


PROMO_MAP = {
    "q": "q",
    "queen": "q",

    "r": "r",
    "rook": "r",
    "castle": "r",

    "b": "b",
    "bishop": "b",

    "n": "n",
    "knight": "n",
    "horse": "n",
}


PIECE_WORDS = {
    "knight": "N",
    "horse": "N",
    "bishop": "B",
    "rook": "R",
    "queen": "Q",
    "king": "K",
}


PIECE_NAMES = {
    chess.PAWN: "pawn",
    chess.KNIGHT: "knight",
    chess.BISHOP: "bishop",
    chess.ROOK: "rook",
    chess.QUEEN: "queen",
    chess.KING: "king",
}


# ============================================================
# GAME STATE
# ============================================================

def load_all():
    if not os.path.exists(STATE_FILE):
        return {}

    with open(
        STATE_FILE,
        "r",
        encoding="utf-8"
    ) as file:
        return json.load(file)


def load_state(handler_input):
    user_id = (
        handler_input
        .request_envelope
        .context
        .system
        .user
        .user_id
    )

    with _STATE_LOCK:
        return load_all().setdefault(
            user_id,
            {
                "history": [],
                "strength_mode": "level",
                "skill_level": 4,
                "elo": 1500,
                "user_color": "white",
            },
        )


def save_state(handler_input, attrs):
    user_id = (
        handler_input
        .request_envelope
        .context
        .system
        .user
        .user_id
    )

    with _STATE_LOCK:
        data = load_all()

        data[user_id] = attrs

        temp_file = f"{STATE_FILE}.tmp"

        with open(
            temp_file,
            "w",
            encoding="utf-8"
        ) as file:
            json.dump(data, file)

        os.replace(
            temp_file,
            STATE_FILE
        )


# ============================================================
# INPUT PARSING
# ============================================================

def parse_file(raw):
    parts = (
        raw or ""
    ).strip().lower().split()

    if not parts:
        return None

    cleaned = re.sub(
        r"[^a-z]",
        "",
        parts[0]
    )

    return NATO_TO_FILE.get(cleaned)


def parse_rank(raw):
    parts = str(
        raw or ""
    ).strip().lower().split()

    if not parts:
        return None

    return WORD_TO_RANK.get(parts[0])


def parse_promo(raw):
    parts = (
        raw or ""
    ).strip().lower().split()

    if not parts:
        return None

    cleaned = re.sub(
        r"[^a-z]",
        "",
        parts[0]
    )

    return PROMO_MAP.get(cleaned)


# ============================================================
# NATURAL CHESS COORDINATE SPEECH
# ============================================================

def speak_square(square):
    """
    Converts chess squares into Alexa-friendly speech.

    Examples:
        b8 -> B eight
        c6 -> C six
        e2 -> E two
        e4 -> E four

    Uses SSML so Alexa pronounces letters individually.
    """

    name = chess.square_name(square)

    letter = name[0].upper()
    number = name[1]

    return (
        f'<say-as interpret-as="characters">'
        f'{letter}'
        f'</say-as> {number}'
    )


# ============================================================
# DESCRIBE CHESS MOVES
# ============================================================

def describe_move(board, move):

    if board.is_kingside_castling(move):
        return "castles kingside"

    if board.is_queenside_castling(move):
        return "castles queenside"

    piece = board.piece_at(
        move.from_square
    )

    if piece is None:
        return "unknown move"

    piece_name = PIECE_NAMES[
        piece.piece_type
    ]

    action = (
        "takes on"
        if board.is_capture(move)
        else "to"
    )

    from_square = speak_square(
        move.from_square
    )

    to_square = speak_square(
        move.to_square
    )

    description = (
        f"{piece_name} "
        f"{from_square} "
        f"{action} "
        f"{to_square}"
    )

    if board.is_en_passant(move):
        description += " en passant"

    if move.promotion:
        description += (
            f" promoting to "
            f"{PIECE_NAMES[move.promotion]}"
        )

    return description


# ============================================================
# REBUILD CHESS BOARD
# ============================================================

def rebuild_board(history):
    board = chess.Board()

    for move_uci in history:
        board.push_uci(move_uci)

    return board


# ============================================================
# STOCKFISH STRENGTH LABEL
# ============================================================

def strength_label(attrs):

    if attrs.get("strength_mode") == "elo":
        return f"rating {attrs['elo']}"

    level = attrs.get(
        "skill_level",
        4
    )

    if level == 20:
        return "level 20, full strength"

    return f"level {level}"


# ============================================================
# STOCKFISH ENGINE MOVE
# ============================================================

def engine_move(board, attrs):

    with chess.engine.SimpleEngine.popen_uci(
        ENGINE_PATH
    ) as engine:

        if attrs.get("strength_mode") == "elo":

            engine.configure({
                "UCI_LimitStrength": True,
                "UCI_Elo": max(
                    1320,
                    min(
                        3190,
                        int(attrs["elo"])
                    )
                ),
            })

        else:

            engine.configure({
                "UCI_LimitStrength": False,
                "Skill Level": max(
                    0,
                    min(
                        20,
                        int(attrs["skill_level"])
                    )
                ),
            })

        result = engine.play(
            board,
            chess.engine.Limit(time=1.1)
        )

        return result.move


# ============================================================
# FREEFORM CHESS MOVE PARSER
# ============================================================

def parse_freeform(board, raw):

    raw_tokens = re.sub(
        r"[^a-z0-9\s]",
        " ",
        (raw or "").lower()
    ).split()

    skip_words = {
        "on",
        "takes",
        "x",
        "move",
    }

    tokens = []

    for token in raw_tokens:

        if token in skip_words:
            continue

        if (
            token == "to"
            and not (
                tokens
                and tokens[-1] in NATO_TO_FILE
            )
        ):
            continue

        tokens.append(token)

    joined = " ".join(tokens)

    kingside_uci = (
        "e1g1"
        if board.turn == chess.WHITE
        else "e8g8"
    )

    queenside_uci = (
        "e1c1"
        if board.turn == chess.WHITE
        else "e8c8"
    )

    # Queenside castling

    if (
        "queenside" in joined
        or "long" in joined
    ):

        move = chess.Move.from_uci(
            queenside_uci
        )

        return (
            move
            if move in board.legal_moves
            else None
        )

    # Kingside castling

    if (
        "kingside" in joined
        or "short" in joined
    ):

        move = chess.Move.from_uci(
            kingside_uci
        )

        return (
            move
            if move in board.legal_moves
            else None
        )

    # General castling

    if "castle" in joined:

        for uci in (
            kingside_uci,
            queenside_uci
        ):

            move = chess.Move.from_uci(
                uci
            )

            if move in board.legal_moves:
                return move

        return None

    # Find spoken squares

    squares = []
    index = 0

    while index < len(tokens):

        match = re.fullmatch(
            r"([a-h])([1-8])",
            tokens[index]
        )

        if match:

            squares.append(
                match.group(1)
                + match.group(2)
            )

            index += 1
            continue

        file_letter = NATO_TO_FILE.get(
            tokens[index]
        )

        rank = (
            WORD_TO_RANK.get(
                tokens[index + 1]
            )
            if index + 1 < len(tokens)
            else None
        )

        if file_letter and rank:

            squares.append(
                file_letter + rank
            )

            index += 2
            continue

        index += 1

    # Coordinate moves

    if len(squares) >= 2:

        for suffix in ("", "q"):

            move = chess.Move.from_uci(
                squares[0]
                + squares[1]
                + suffix
            )

            if move in board.legal_moves:
                return move

    # Piece moves

    elif len(squares) == 1:

        piece_letter = next(
            (
                PIECE_WORDS[token]
                for token in tokens
                if token in PIECE_WORDS
            ),
            ""
        )

        for pattern in (
            f"{piece_letter}{squares[0]}",
            f"{piece_letter}x{squares[0]}"
        ):

            try:
                return board.parse_san(
                    pattern
                )

            except ValueError:
                pass

    return None
