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
        ev = (
            f"mate in {abs(sc.mate())}"
            if sc.is_mate()
            else f"{sc.score(mate_score=10000) / 100.0:+.1f} pawns"
        )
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
                c1 = (
                    (10000 - abs(sc1.mate()) * 100 if sc1.mate() > 0 else -10000 + abs(sc1.mate()) * 100)
                    if sc1.is_mate()
                    else sc1.score(mate_score=10000)
                )
                pv1 = i1.get("pv", [])
                best = describe_move(b, pv1[0]) if pv1 else ""
                played, mnum = describe_move(b, m), b.fullmove_number
                b.push(m)
                c2 = eval_cp(b, mover, eng, limit=0.05)
                loss = max(0, c1 - c2)
                n_moves += 1
                loss_sum += min(loss, 1000)
                tag = (
                    "blunder" if loss >= 250
                    else "mistake" if loss >= 120
                    else "inaccuracy" if loss >= 60
                    else "good"
                )
                if tag != "good":
                    counts[tag] += 1
                    worst.append((loss, mnum, tag, played, best))
        acpl = round(loss_sum / max(1, n_moves))
        msg = (
            f"Over {n_moves} moves, average loss was {acpl} centipawns: "
            f"{counts['blunder']} blunders, {counts['mistake']} mistakes, "
            f"{counts['inaccuracy']} inaccuracies."
        )
        if worst:
            worst.sort(reverse=True)
            loss, mnum, tag, played, best = worst[0]
            msg += f" Biggest slip: move {mnum}, {played} was a {tag}; {best} was stronger."
        return hi.response_builder.speak(msg).ask("Say new game or carry on.").response


class HelpHandler(AbstractRequestHandler):
    def can_handle(self, hi):
        return is_intent_name("AMAZON.HelpIntent")(hi)

    def handle(self, hi):
        return (
            hi.response_builder
            .speak("Call echo 2 to echo 4, play knight f 3, castle kingside, level 0 to 20, set rating, undo, hint, or review the game.")
            .ask("Your move.")
            .response
        )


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
