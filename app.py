import random
import chess
import chess.engine
from flask import Flask, jsonify, request
from ask_sdk_core.dispatch_components import AbstractExceptionHandler, AbstractRequestHandler
from ask_sdk_core.serialize import DefaultSerializer
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.utils import get_slot_value, is_intent_name, is_request_type
from ask_sdk_model import RequestEnvelope
from engine_helpers import (
    ENGINE_PATH, FILE_TO_NATO, PIECE_NAMES, describe_move, engine_move,
    load_state, parse_file, parse_freeform, parse_promo, parse_rank,
    rebuild_board, save_state, speak_square, strength_label,
)

SKILL_ID = "amzn1.ask.skill.3e69eeca-228d-4333-b59b-2550957a32fb"
QUIET_LEADS = ["I'll go", "Going", "Let's try", "I'll play", "Stepping"]
CAPTURE_LEADS = ["Taking that —", "I'll grab it:", "Snagging that one,", "Capturing —"]
REPROMPTS = ["Over to you.", "Your turn.", "What's your reply?", "Ready when you are."]

def status_suffix(b):
    if b.is_checkmate():
        return " Checkmate. Say review the game or new game."
    if b.is_stalemate():
        return " That's stalemate."
    if b.is_insufficient_material():
        return " Draw by insufficient material."
    return " Check." if b.is_check() else ""

def play_turn(hi, attrs, board, move):
    board.push(move)
    attrs["history"].append(move.uci())
    if board.is_game_over():
        save_state(hi, attrs)
        return hi.response_builder.speak(f"Nice finish.{status_suffix(board)}").ask("Say review the game or new game.").response
    reply = engine_move(board, attrs)
    lead = random.choice(CAPTURE_LEADS if board.is_capture(reply) else QUIET_LEADS)
    text = describe_move(board, reply)
    board.push(reply)
    attrs["history"].append(reply.uci())
    save_state(hi, attrs)
    return hi.response_builder.speak(f"{lead} {text}.{status_suffix(board)}").ask(random.choice(REPROMPTS)).response

def eval_cp(board, pov_color, eng, limit=0.05):
    if board.is_checkmate():
        return -10000 if board.turn == pov_color else 10000
    if board.is_stalemate() or board.is_insufficient_material():
        return 0
    score = eng.analyse(board, chess.engine.Limit(time=limit))["score"].pov(pov_color)
    if score.is_mate():
        m = abs(score.mate()) * 100
        return 10000 - m if score.mate() > 0 else -10000 + m
    return score.score(mate_score=10000)

class LaunchHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_request_type("LaunchRequest")(hi)
    def handle(self, hi):
        a = load_state(hi)
        save_state(hi, a)
        return hi.response_builder.speak(f"Board's ready at {strength_label(a)}, playing {a['user_color']}, {len(a['history'])} half moves in.").ask(random.choice(REPROMPTS)).response

class NewGameHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("NewGameIntent")(hi)
    def handle(self, hi):
        a = load_state(hi)
        col = "black" if "black" in (get_slot_value(hi, "color") or "").lower() else "white"
        a["history"], a["user_color"] = [], col
        if col == "black":
            b = chess.Board()
            r = engine_move(b, a)
            a["history"].append(r.uci())
            save_state(hi, a)
            msg = f"Fresh board at {strength_label(a)}. You're black, so I open with {describe_move(b, r)}."
        else:
            save_state(hi, a)
            msg = f"Fresh board at {strength_label(a)}. You're white — kick us off."
        return hi.response_builder.speak(msg).ask(random.choice(REPROMPTS)).response

class SetLevelHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("SetLevelIntent")(hi)
    def handle(self, hi):
        a = load_state(hi)
        try:
            lvl = max(0, min(20, int(get_slot_value(hi, "level"))))
        except (TypeError, ValueError):
            return hi.response_builder.speak("Pick a Stockfish level from 0 to 20.").ask("Which level?").response
        a["strength_mode"], a["skill_level"] = "level", lvl
        save_state(hi, a)
        msg = "Gloves off — level 20, full strength." if lvl == 20 else f"Switched to Stockfish level {lvl}."
        return hi.response_builder.speak(msg).ask(random.choice(REPROMPTS)).response

class SetEloHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("SetEloIntent")(hi)
    def handle(self, hi):
        a = load_state(hi)
        try:
            elo = max(1320, min(3190, int(get_slot_value(hi, "elo"))))
        except (TypeError, ValueError):
            return hi.response_builder.speak("Give a rating from 1320 to 3190.").ask("What rating?").response
        a["strength_mode"], a["elo"] = "elo", elo
        save_state(hi, a)
        return hi.response_builder.speak(f"Dialled in to roughly {elo}.").ask(random.choice(REPROMPTS)).response

class MoveHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("MoveIntent")(hi)
    def handle(self, hi):
        ff, fr = parse_file(get_slot_value(hi, "from_file")), parse_rank(get_slot_value(hi, "from_rank"))
        tf, tr = parse_file(get_slot_value(hi, "to_file")), parse_rank(get_slot_value(hi, "to_rank"))
        promo = parse_promo(get_slot_value(hi, "promo"))
        if not all([ff, fr, tf, tr]):
            return hi.response_builder.speak("Missed a square — try echo 2 to echo 4.").ask("Try again.").response
        a = load_state(hi)
        b = rebuild_board(a["history"])
        for suf in ([promo] if promo else ["", "q"]):
            try:
                c = chess.Move.from_uci(f"{ff}{fr}{tf}{tr}{suf}")
                if c in b.legal_moves:
                    return play_turn(hi, a, b, c)
            except ValueError:
                pass
        return hi.response_builder.speak(f"{FILE_TO_NATO[ff]} {fr} to {FILE_TO_NATO[tf]} {tr} isn't legal here.").ask("Try again.").response

class TextMoveHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("TextMoveIntent")(hi)
    def handle(self, hi):
        a = load_state(hi)
        b = rebuild_board(a["history"])
        move = parse_freeform(b, get_slot_value(hi, "spoken_move"))
        if not move:
            return hi.response_builder.speak("Couldn't match that move — calling both squares always works.").ask("Try again.").response
        return play_turn(hi, a, b, move)

class UndoHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("UndoIntent")(hi)
    def handle(self, hi):
        a = load_state(hi)
        h = a["history"]
        user_turn = chess.WHITE if a["user_color"] == "white" else chess.BLACK
        min_len = 1 if user_turn == chess.BLACK else 0
        if len(h) <= min_len:
            return hi.response_builder.speak("Nothing to take back yet.").ask(random.choice(REPROMPTS)).response
        h.pop()
        while len(h) > min_len and rebuild_board(h).turn != user_turn:
            h.pop()
        save_state(hi, a)
        return hi.response_builder.speak("Taken back — your move.").ask(random.choice(REPROMPTS)).response

class RepeatLastHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("RepeatLastIntent")(hi)
    def handle(self, hi):
        h = load_state(hi)["history"]
        msg = "No moves yet." if not h else f"Last move was {describe_move(rebuild_board(h[:-1]), chess.Move.from_uci(h[-1]))}."
        return hi.response_builder.speak(msg).ask(random.choice(REPROMPTS)).response

class BoardCheckHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("BoardCheckIntent")(hi)
    def handle(self, hi):
        b = rebuild_board(load_state(hi)["history"])
        order = (chess.KING, chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT, chess.PAWN)
        parts = [
            f"{lbl}: " + ", ".join(f"{PIECE_NAMES[pt]} {' '.join(chess.square_name(s) for s in b.pieces(pt, col))}" for pt in order if b.pieces(pt, col))
            for col, lbl in ((chess.WHITE, "White"), (chess.BLACK, "Black"))
        ]
        return hi.response_builder.speak(". ".join(parts) + ".").ask(random.choice(REPROMPTS)).response

class SquareMovesHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("SquareMovesIntent")(hi)
    def handle(self, hi):
        sf, sr = parse_file(get_slot_value(hi, "sq_file")), parse_rank(get_slot_value(hi, "sq_rank"))
        if not sf or not sr:
            return hi.response_builder.speak("Name a square like golf 1.").ask("Which square?").response
        b = rebuild_board(load_state(hi)["history"])
        sq = chess.parse_square(f"{sf}{sr}")
        tgts = [speak_square(m.to_square) for m in b.legal_moves if m.from_square == sq]
        msg = f"Nothing legal from {FILE_TO_NATO[sf]} {sr}." if not tgts else f"From {FILE_TO_NATO[sf]} {sr}: {', '.join(tgts)}."
        return hi.response_builder.speak(msg).ask(random.choice(REPROMPTS)).response
        class HintHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("HintIntent")(hi)
    def handle(self, hi):
        b = rebuild_board(load_state(hi)["history"])
        with chess.engine.SimpleEngine.popen_uci(ENGINE_PATH) as eng:
            eng.configure({"UCI_LimitStrength": False, "Skill Level": 20})
            info = eng.analyse(b, chess.engine.Limit(time=1.0))
        pv = info.get("pv", [])
        sc = info["score"].pov(b.turn)
        ev = f"mate in {abs(sc.mate())}" if sc.is_mate() else f"{sc.score(mate_score=10000) / 100.0:+.1f} pawns"
        msg = f"Looks like {ev}." if not pv else f"I'd look at {describe_move(b, pv[0])}, around {ev}."
        return hi.response_builder.speak(msg).ask(random.choice(REPROMPTS)).response
        
        class ReviewHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("ReviewIntent")(hi)
    def handle(self, hi):
        a = load_state(hi)
        h = a["history"]
        if not h:
            return hi.response_builder.speak("No moves to review yet.").ask(random.choice(REPROMPTS)).response
        user_w = a["user_color"] == "white"
        start = max(0, len(h) - 60)
        b = rebuild_board(h[:start])
        counts = {"inaccuracy": 0, "mistake": 0, "blunder": 0}
        loss_sum, n_moves, worst = 0, 0, []
        with chess.engine.SimpleEngine.popen_uci(ENGINE_PATH) as eng:
            eng.configure({"UCI_LimitStrength": False, "Skill Level": 20})
            for idx in range(start, len(h)):
                m = chess.Move.from_uci(h[idx])
                mover = b.turn
                if (mover == chess.WHITE) != user_w:
                    b.push(m)
                    continue
                i1 = eng.analyse(b, chess.engine.Limit(time=0.05))
                sc1 = i1["score"].pov(mover)
                c1 = (10000 - abs(sc1.mate()) * 100 if sc1.mate() > 0 else -10000 + abs(sc1.mate()) * 100) if sc1.is_mate() else sc1.score(mate_score=10000)
                pv1 = i1.get("pv", [])
                best = describe_move(b, pv1[0]) if pv1 else ""
                played, mnum = describe_move(b, m), b.fullmove_number
                b.push(m)
                c2 = eval_cp(b, mover, eng, limit=0.05)
                loss = max(0, c1 - c2)
                n_moves += 1
                loss_sum += min(loss, 1000)
                tag = "blunder" if loss >= 250 else "mistake" if loss >= 120 else "inaccuracy" if loss >= 60 else "good"
                if tag != "good":
                    counts[tag] += 1
                    worst.append((loss, mnum, tag, played, best))
        acpl = round(loss_sum / max(1, n_moves))
        msg = f"Over {n_moves} moves, average loss was {acpl} centipawns: {counts['blunder']} blunders, {counts['mistake']} mistakes, {counts['inaccuracy']} inaccuracies."
        if worst:
            worst.sort(reverse=True)
            loss, mnum, tag, played, best = worst[0]
            msg += f" Biggest slip: move {mnum}, {played} was a {tag}; {best} was stronger."
        return hi.response_builder.speak(msg).ask("Say new game or carry on.").response

class HelpHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("AMAZON.HelpIntent")(hi)
    def handle(self, hi):
        return hi.response_builder.speak("Call echo 2 to echo 4, play knight f 3, castle kingside, level 0 to 20, set rating, undo, hint, or review the game.").ask("Your move.").response

class StopHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("AMAZON.CancelIntent")(hi) or is_intent_name("AMAZON.StopIntent")(hi)
    def handle(self, hi):
        return hi.response_builder.speak("Saved where we left off.").response

class EndHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_request_type("SessionEndedRequest")(hi)
    def handle(self, hi):
        return hi.response_builder.response

class ErrorHandler(AbstractExceptionHandler):
    def can_handle(self, hi, ex):
        return True
    def handle(self, hi, ex):
        return hi.response_builder.speak("Something tripped up there — say that move again.").ask("Go ahead.").response

sb = SkillBuilder()
for h in (
    LaunchHandler, NewGameHandler, SetLevelHandler, SetEloHandler,
    MoveHandler, TextMoveHandler, UndoHandler, RepeatLastHandler,
    BoardCheckHandler, SquareMovesHandler, HintHandler, ReviewHandler,
    HelpHandler, StopHandler, EndHandler,
):
    sb.add_request_handler(h())
sb.add_exception_handler(ErrorHandler())

app = Flask(__name__)
serializer = DefaultSerializer()
skill = sb.create()

@app.route("/health")
def health():
    return "ok", 200

@app.route("/", methods=["GET"])
def index():
    return "stockchess running", 200

@app.route("/", methods=["POST"])
def alexa_webhook():
    envelope = serializer.deserialize(request.get_data(as_text=True), RequestEnvelope)
    if envelope.context.system.application.application_id != SKILL_ID:
        return "Invalid skill ID", 403
    return jsonify(serializer.serialize(skill.invoke(envelope, None)))
