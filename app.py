import random
import chess
import chess.engine

from flask import Flask, jsonify, request

from ask_sdk_core.dispatch_components import (
    AbstractExceptionHandler,
    AbstractRequestHandler,
)
from ask_sdk_core.serialize import DefaultSerializer
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.utils import (
    get_slot_value,
    is_intent_name,
    is_request_type,
)
from ask_sdk_model import RequestEnvelope

from engine_helpers import (
    ENGINE_PATH,
    FILE_TO_NATO,
    PIECE_NAMES,
    describe_move,
    engine_move,
    load_state,
    parse_file,
    parse_freeform,
    parse_promo,
    parse_rank,
    rebuild_board,
    save_state,
    speak_square,
    strength_label,
)


SKILL_ID = "amzn1.ask.skill.3e69eeca-228d-4333-b59b-2550957a32fb"

QUIET_LEADS = [
    "I'll go",
    "Going",
    "Let's try",
    "I'll play",
    "Stepping",
]

CAPTURE_LEADS = [
    "Taking that",
    "I'll grab it",
    "Snagging that one",
    "Capturing",
]

REPROMPTS = [
    "Over to you.",
    "Your turn.",
    "What's your reply?",
    "Ready when you are.",
]


def status_suffix(board):
    if board.is_checkmate():
        return " Checkmate. Say review the game or new game."

    if board.is_stalemate():
        return " That's stalemate."

    if board.is_insufficient_material():
        return " Draw by insufficient material."

    return " Check." if board.is_check() else ""


def play_turn(handler_input, attrs, board, move):
    board.push(move)
    attrs["history"].append(move.uci())

    if board.is_game_over():
        save_state(handler_input, attrs)

        return (
            handler_input.response_builder
            .speak(f"Nice finish.{status_suffix(board)}")
            .ask("Say review the game or new game.")
            .response
        )

    reply = engine_move(board, attrs)

    lead = random.choice(
        CAPTURE_LEADS if board.is_capture(reply) else QUIET_LEADS
    )

    text = describe_move(board, reply)

    board.push(reply)
    attrs["history"].append(reply.uci())

    save_state(handler_input, attrs)

    return (
        handler_input.response_builder
        .speak(f"{lead} {text}.{status_suffix(board)}")
        .ask(random.choice(REPROMPTS))
        .response
    )


def eval_cp(board, pov_color, eng, limit=0.05):
    if board.is_checkmate():
        return -10000 if board.turn == pov_color else 10000

    if board.is_stalemate() or board.is_insufficient_material():
        return 0

    score = eng.analyse(
        board,
        chess.engine.Limit(time=limit)
    )["score"].pov(pov_color)

    if score.is_mate():
        m = abs(score.mate()) * 100

        return (
            10000 - m
            if score.mate() > 0
            else -10000 + m
        )

    return score.score(mate_score=10000)


# ============================================================
# LAUNCH HANDLER
# ============================================================

class LaunchHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_request_type("LaunchRequest")(handler_input)

    def handle(self, handler_input):
        a = load_state(handler_input)

        save_state(handler_input, a)

        message = (
            f"Board's ready at {strength_label(a)}, "
            f"playing {a['user_color']}, "
            f"{len(a['history'])} half moves in."
        )

        return (
            handler_input.response_builder
            .speak(message)
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# NEW GAME
# ============================================================

class NewGameHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("NewGameIntent")(handler_input)

    def handle(self, handler_input):
        a = load_state(handler_input)

        col = (
            "black"
            if "black" in (
                get_slot_value(handler_input, "color") or ""
            ).lower()
            else "white"
        )

        a["history"] = []
        a["user_color"] = col

        if col == "black":
            board = chess.Board()

            move = engine_move(board, a)

            a["history"].append(move.uci())

            save_state(handler_input, a)

            message = (
                f"Fresh board at {strength_label(a)}. "
                f"You're black, so I open with "
                f"{describe_move(board, move)}."
            )

        else:
            save_state(handler_input, a)

            message = (
                f"Fresh board at {strength_label(a)}. "
                "You're white. Kick us off."
            )

        return (
            handler_input.response_builder
            .speak(message)
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# SET STOCKFISH LEVEL
# ============================================================

class SetLevelHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("SetLevelIntent")(handler_input)

    def handle(self, handler_input):
        a = load_state(handler_input)

        try:
            level = max(
                0,
                min(
                    20,
                    int(get_slot_value(handler_input, "level"))
                )
            )

        except (TypeError, ValueError):
            return (
                handler_input.response_builder
                .speak("Pick a Stockfish level from 0 to 20.")
                .ask("Which level?")
                .response
            )

        a["strength_mode"] = "level"
        a["skill_level"] = level

        save_state(handler_input, a)

        message = (
            "Gloves off. Level 20, full strength."
            if level == 20
            else f"Switched to Stockfish level {level}."
        )

        return (
            handler_input.response_builder
            .speak(message)
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# SET ELO
# ============================================================

class SetEloHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("SetEloIntent")(handler_input)

    def handle(self, handler_input):
        a = load_state(handler_input)

        try:
            elo = max(
                1320,
                min(
                    3190,
                    int(get_slot_value(handler_input, "elo"))
                )
            )

        except (TypeError, ValueError):
            return (
                handler_input.response_builder
                .speak("Give a rating from 1320 to 3190.")
                .ask("What rating?")
                .response
            )

        a["strength_mode"] = "elo"
        a["elo"] = elo

        save_state(handler_input, a)

        return (
            handler_input.response_builder
            .speak(f"Dialled in to roughly {elo}.")
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# MOVE HANDLER
# ============================================================

class MoveHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("MoveIntent")(handler_input)

    def handle(self, handler_input):
        ff = parse_file(get_slot_value(handler_input, "from_file"))
        fr = parse_rank(get_slot_value(handler_input, "from_rank"))

        tf = parse_file(get_slot_value(handler_input, "to_file"))
        tr = parse_rank(get_slot_value(handler_input, "to_rank"))

        promo = parse_promo(
            get_slot_value(handler_input, "promo")
        )

        if not all([ff, fr, tf, tr]):
            return (
                handler_input.response_builder
                .speak(
                    "Missed a square. Try echo 2 to echo 4."
                )
                .ask("Try again.")
                .response
            )

        a = load_state(handler_input)

        board = rebuild_board(a["history"])

        for suffix in ([promo] if promo else ["", "q"]):
            try:
                move = chess.Move.from_uci(
                    f"{ff}{fr}{tf}{tr}{suffix}"
                )

                if move in board.legal_moves:
                    return play_turn(
                        handler_input,
                        a,
                        board,
                        move
                    )

            except ValueError:
                pass

        message = (
            f"{FILE_TO_NATO[ff]} {fr} to "
            f"{FILE_TO_NATO[tf]} {tr} "
            "isn't legal here."
        )

        return (
            handler_input.response_builder
            .speak(message)
            .ask("Try again.")
            .response
        )


# ============================================================
# TEXT MOVE
# ============================================================

class TextMoveHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("TextMoveIntent")(handler_input)

    def handle(self, handler_input):
        a = load_state(handler_input)

        board = rebuild_board(a["history"])

        move = parse_freeform(
            board,
            get_slot_value(handler_input, "spoken_move")
        )

        if not move:
            return (
                handler_input.response_builder
                .speak(
                    "Couldn't match that move. "
                    "Calling both squares always works."
                )
                .ask("Try again.")
                .response
            )

        return play_turn(
            handler_input,
            a,
            board,
            move
        )


# ============================================================
# UNDO
# ============================================================

class UndoHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("UndoIntent")(handler_input)

    def handle(self, handler_input):
        a = load_state(handler_input)

        history = a["history"]

        user_turn = (
            chess.WHITE
            if a["user_color"] == "white"
            else chess.BLACK
        )

        min_len = 1 if user_turn == chess.BLACK else 0

        if len(history) <= min_len:
            return (
                handler_input.response_builder
                .speak("Nothing to take back yet.")
                .ask(random.choice(REPROMPTS))
                .response
            )

        history.pop()

        while (
            len(history) > min_len
            and rebuild_board(history).turn != user_turn
        ):
            history.pop()

        save_state(handler_input, a)

        return (
            handler_input.response_builder
            .speak("Taken back. Your move.")
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# REPEAT LAST MOVE
# ============================================================

class RepeatLastHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("RepeatLastIntent")(handler_input)

    def handle(self, handler_input):
        history = load_state(handler_input)["history"]

        if not history:
            message = "No moves yet."

        else:
            board = rebuild_board(history[:-1])

            move = chess.Move.from_uci(history[-1])

            message = (
                f"Last move was "
                f"{describe_move(board, move)}."
            )

        return (
            handler_input.response_builder
            .speak(message)
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# BOARD CHECK
# ============================================================

class BoardCheckHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("BoardCheckIntent")(handler_input)

    def handle(self, handler_input):
        board = rebuild_board(
            load_state(handler_input)["history"]
        )

        order = (
            chess.KING,
            chess.QUEEN,
            chess.ROOK,
            chess.BISHOP,
            chess.KNIGHT,
            chess.PAWN,
        )

        parts = []

        for color, label in (
            (chess.WHITE, "White"),
            (chess.BLACK, "Black"),
        ):
            descriptions = []

            for piece_type in order:
                squares = board.pieces(piece_type, color)

                if squares:
                    positions = " ".join(
                        chess.square_name(square)
                        for square in squares
                    )

                    descriptions.append(
                        f"{PIECE_NAMES[piece_type]} {positions}"
                    )

            parts.append(
                f"{label}: " + ", ".join(descriptions)
            )

        return (
            handler_input.response_builder
            .speak(". ".join(parts) + ".")
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# LEGAL MOVES FROM SQUARE
# ============================================================

class SquareMovesHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("SquareMovesIntent")(handler_input)

    def handle(self, handler_input):
        sf = parse_file(
            get_slot_value(handler_input, "sq_file")
        )

        sr = parse_rank(
            get_slot_value(handler_input, "sq_rank")
        )

        if not sf or not sr:
            return (
                handler_input.response_builder
                .speak("Name a square like golf 1.")
                .ask("Which square?")
                .response
            )

        board = rebuild_board(
            load_state(handler_input)["history"]
        )

        square = chess.parse_square(f"{sf}{sr}")

        targets = [
            speak_square(move.to_square)
            for move in board.legal_moves
            if move.from_square == square
        ]

        if not targets:
            message = (
                f"Nothing legal from {FILE_TO_NATO[sf]} {sr}."
            )

        else:
            message = (
                f"From {FILE_TO_NATO[sf]} {sr}: "
                f"{', '.join(targets)}."
            )

        return (
            handler_input.response_builder
            .speak(message)
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# HINT
# ============================================================

class HintHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("HintIntent")(handler_input)

    def handle(self, handler_input):
        board = rebuild_board(
            load_state(handler_input)["history"]
        )

        if board.is_game_over():
            return (
                handler_input.response_builder
                .speak("The game is over. Say new game or review.")
                .ask("What would you like to do?")
                .response
            )

        with chess.engine.SimpleEngine.popen_uci(
            ENGINE_PATH
        ) as engine:

            engine.configure({
                "UCI_LimitStrength": False,
                "Skill Level": 20,
            })

            info = engine.analyse(
                board,
                chess.engine.Limit(time=1.0)
            )

        pv = info.get("pv", [])

        score = info["score"].pov(board.turn)

        if score.is_mate():
            evaluation = (
                f"mate in {abs(score.mate())}"
            )

        else:
            evaluation = (
                f"{score.score(mate_score=10000) / 100.0:+.1f} pawns"
            )

        if not pv:
            message = f"Looks like {evaluation}."

        else:
            message = (
                f"I'd look at {describe_move(board, pv[0])}, "
                f"around {evaluation}."
            )

        return (
            handler_input.response_builder
            .speak(message)
            .ask(random.choice(REPROMPTS))
            .response
        )


# ============================================================
# GAME REVIEW
# ============================================================

class ReviewHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name("ReviewIntent")(handler_input)

    def handle(self, handler_input):
        a = load_state(handler_input)

        history = a["history"]

        if not history:
            return (
                handler_input.response_builder
                .speak("No moves to review yet.")
                .ask(random.choice(REPROMPTS))
                .response
            )

        user_white = a["user_color"] == "white"

        start = max(0, len(history) - 60)

        board = rebuild_board(history[:start])

        counts = {
            "inaccuracy": 0,
            "mistake": 0,
            "blunder": 0,
        }

        loss_sum = 0
        n_moves = 0
        worst = []

        with chess.engine.SimpleEngine.popen_uci(
            ENGINE_PATH
        ) as engine:

            engine.configure({
                "UCI_LimitStrength": False,
                "Skill Level": 20,
            })

            for idx in range(start, len(history)):
                move = chess.Move.from_uci(history[idx])

                mover = board.turn

                if (mover == chess.WHITE) != user_white:
                    board.push(move)
                    continue

                info = engine.analyse(
                    board,
                    chess.engine.Limit(time=0.05)
                )

                score_before = info["score"].pov(mover)

                if score_before.is_mate():
                    mate = score_before.mate()

                    c1 = (
                        10000 - abs(mate) * 100
                        if mate > 0
                        else -10000 + abs(mate) * 100
                    )

                else:
                    c1 = score_before.score(
                        mate_score=10000
                    )

                pv = info.get("pv", [])

                best = (
                    describe_move(board, pv[0])
                    if pv
                    else ""
                )

                played = describe_move(board, move)

                move_number = board.fullmove_number

                board.push(move)

                c2 = eval_cp(
                    board,
                    mover,
                    engine,
                    limit=0.05
                )

                loss = max(0, c1 - c2)

                n_moves += 1

                loss_sum += min(loss, 1000)

                if loss >= 250:
                    tag = "blunder"

                elif loss >= 120:
                    tag = "mistake"

                elif loss >= 60:
                    tag = "inaccuracy"

                else:
                    tag = "good"

                if tag != "good":
                    counts[tag] += 1

                    worst.append((
                        loss,
                        move_number,
                        tag,
                        played,
                        best,
                    ))

        acpl = round(
            loss_sum / max(1, n_moves)
        )

        message = (
            f"Over {n_moves} moves, "
            f"average loss was {acpl} centipawns: "
            f"{counts['blunder']} blunders, "
            f"{counts['mistake']} mistakes, "
            f"{counts['inaccuracy']} inaccuracies."
        )

        if worst:
            worst.sort(reverse=True)

            loss, move_number, tag, played, best = worst[0]

            message += (
                f" Biggest slip: move {move_number}, "
                f"{played} was a {tag}; "
                f"{best} was stronger."
            )

        return (
            handler_input.response_builder
            .speak(message)
            .ask("Say new game or carry on.")
            .response
        )


# ============================================================
# HELP
# ============================================================

class HelpHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_intent_name(
            "AMAZON.HelpIntent"
        )(handler_input)

    def handle(self, handler_input):
        message = (
            "Call echo 2 to echo 4, "
            "play knight f 3, "
            "castle kingside, "
            "level 0 to 20, "
            "set rating, "
            "undo, hint, "
            "or review the game."
        )

        return (
            handler_input.response_builder
            .speak(message)
            .ask("Your move.")
            .response
        )


# ============================================================
# STOP
# ============================================================

class StopHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return (
            is_intent_name("AMAZON.CancelIntent")(handler_input)
            or is_intent_name("AMAZON.StopIntent")(handler_input)
        )

    def handle(self, handler_input):
        return (
            handler_input.response_builder
            .speak("Saved where we left off.")
            .response
        )


# ============================================================
# SESSION END
# ============================================================

class EndHandler(AbstractRequestHandler):

    def can_handle(self, handler_input):
        return is_request_type(
            "SessionEndedRequest"
        )(handler_input)

    def handle(self, handler_input):
        return handler_input.response_builder.response


# ============================================================
# ERROR HANDLER
# ============================================================

class ErrorHandler(AbstractExceptionHandler):

    def can_handle(self, handler_input, exception):
        return True

    def handle(self, handler_input, exception):
        app.logger.exception(
            "Alexa handler failed",
            exc_info=exception
        )

        return (
            handler_input.response_builder
            .speak(
                "Something tripped up there. "
                "Say that move again."
            )
            .ask("Go ahead.")
            .response
        )


# ============================================================
# REGISTER ALEXA HANDLERS
# ============================================================

sb = SkillBuilder()

for handler_class in (
    LaunchHandler,
    NewGameHandler,
    SetLevelHandler,
    SetEloHandler,
    MoveHandler,
    TextMoveHandler,
    UndoHandler,
    RepeatLastHandler,
    BoardCheckHandler,
    SquareMovesHandler,
    HintHandler,
    ReviewHandler,
    HelpHandler,
    StopHandler,
    EndHandler,
):
    sb.add_request_handler(handler_class())

sb.add_exception_handler(ErrorHandler())


# ============================================================
# FLASK APPLICATION
# ============================================================

app = Flask(__name__)

serializer = DefaultSerializer()

skill = sb.create()


# ============================================================
# HEALTH CHECK
# ============================================================

@app.route("/health", methods=["GET"])
def health():
    return "ok", 200


# ============================================================
# WEBSITE ROOT
# ============================================================

@app.route("/", methods=["GET"])
def index():
    return "stockchess running", 200


# ============================================================
# ALEXA WEBHOOK
# ============================================================

@app.route("/", methods=["POST"])
def alexa_webhook():

    try:
        envelope = serializer.deserialize(
            request.get_data(as_text=True),
            RequestEnvelope
        )

        application_id = (
            envelope.context.system.application.application_id
        )

        if application_id != SKILL_ID:
            return "Invalid skill ID", 403

        response = skill.invoke(envelope, None)

        return jsonify(
            serializer.serialize(response)
        )

    except Exception:
        app.logger.exception(
            "Alexa webhook request failed"
        )

        return jsonify({
            "error": "Internal server error"
        }), 500


# ============================================================
# LOCAL DEVELOPMENT
# ============================================================

if __name__ == "__main__":
    import os

    port = int(os.environ.get("PORT", 5000))

    app.run(
        host="0.0.0.0",
        port=port
    )
