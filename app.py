"""
Dominó Brasileiro Online — Flask + Socket.IO
Salas 1x1 ou 2x2 · 7 peças por jogador · 4 mãos = 1 partida · melhor de 3 partidas = queda
"""
import os
import random
import secrets
import threading
import time

from flask import Flask, render_template
from flask_socketio import SocketIO, emit, join_room, leave_room
from flask import request

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(16)
socketio = SocketIO(app, async_mode="threading", cors_allowed_origins="*",
                    ping_interval=15, ping_timeout=30)

# ----------------------------- Configuração -----------------------------
MAOS_PARA_PARTIDA = 4      # vitórias (mãos) para ganhar uma partida
PARTIDAS_PARA_QUEDA = 2    # melhor de 3
PECAS_POR_JOGADOR = 7
TEMPO_ENTRE_MAOS = 11       # segundos mostrando o resultado antes da próxima mão
LOBBY_GRACE = 25           # segundos até liberar a cadeira de quem caiu no lobby
TEMPO_JOGADA = 30          # segundos para cada jogada
TEMPO_OFFLINE = 8          # se o jogador caiu da internet, a robô joga por ele depois disso
TEMPO_PASSE = 1.8          # segundos mostrando "PASSOU" antes de ir para o próximo
QUICAR_APOS = 2            # estouros de tempo seguidos até ser quicado (a robô assume a vaga)
NOMES_ROBO = ["Robô Zuleica", "Robô Tonhão", "Robô Cida", "Robô Juvenal", "Robô Neusa"]
FALAS_ROBO = {
    "bateu": ["Bateu! Vai pra casa! 🏠", "Senta e chora! 😂", "Aprende com a máquina 😎", "Bip bop, ganhei! 🤖",
              "Pode chamar o VAR 📺"],
    "carroca": ["Toma essa carroça! 🐴", "Olha a carroça! 🔥", "Bip! Carroça na mesa 😏"],
    "passou": ["Me trancaram 😤", "Pedra boa não vem nunca! 😩", "Erro 404: pedra não encontrada 🤖",
               "Embaralhou direito isso? 🤨"],
    "perdeu": ["Que sorte, hein?! 🍀", "Roubado isso aí! 😠", "Vou reiniciar e voltar mais forte 🔌"],
}
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

RNG = random.SystemRandom()  # embaralhamento forte, usa a aleatoriedade do sistema
LOCK = threading.RLock()
ROOMS = {}   # code -> room
SIDS = {}    # sid -> (code, token)
OWNER_FLAG = {}  # sid -> entrou com o código do dono


# ----------------------------- Utilidades -----------------------------
def all_tiles():
    return [(a, b) for a in range(7) for b in range(a, 7)]


def new_code():
    while True:
        c = "".join(random.choices(CODE_CHARS, k=4))
        if c not in ROOMS:
            return c


# Código secreto do dono: quem entra com ele no nome vê todas as pedras (modo espião 🕵️).
# Pode mudar no Render em Environment → CODIGO_DONO, sem mexer no código.
CODIGO_DONO = os.environ.get("CODIGO_DONO", "an_1980_04").strip().lower()


def is_owner(raw):
    return bool(CODIGO_DONO) and CODIGO_DONO in str(raw or "").lower()


def clean_name(name):
    name = str(name or "").strip()
    if is_owner(name):
        # "Carlos an_1980_04" aparece só como "Carlos"; o nome exato do código continua aparecendo
        i = name.lower().find(CODIGO_DONO)
        sem = (name[:i] + name[i + len(CODIGO_DONO):]).strip(" -_#.")
        name = sem or name
    return name[:14] or "Jogador"


def make_room(code, n, password="", owner=""):
    return {
        "code": code, "n": n, "password": password, "owner": owner, "seats": [None] * n, "state": "lobby",
        "maos": [0, 0], "partidas": [0, 0],
        "hands": [[] for _ in range(n)], "boneyard": [], "chain": [],
        "turn": 0, "required": None, "passes": 0,
        "last_winner": None, "last_starter": 0, "new_partida": True,
        "round_result": None, "champion": None, "round_id": 0,
        "last_play": None, "last_bought": {}, "next_at": 0,
        "events": [], "last_seen": time.time(), "chat_at": {},
        "deadline": 0, "turn_total": 0, "turn_key": None, "strikes": {}, "private": False,
        "level": "medio", "lacks": [set() for _ in range(n)],
    }


def seat_of(room, token):
    for i, s in enumerate(room["seats"]):
        if s and s["token"] == token:
            return i
    return None


def team_of(seat):
    return seat % 2  # 1x1: cadeira 0 x 1 · 2x2: (0,2) x (1,3)


def ends(room):
    ch = room["chain"]
    if not ch:
        return None
    return ch[0][0], ch[-1][1]


def fits(room, tile):
    if room["required"] is not None:
        return tuple(tile) == tuple(room["required"])
    e = ends(room)
    if e is None:
        return True
    return e[0] in tile or e[1] in tile


def playable_idx(room, seat):
    return [i for i, t in enumerate(room["hands"][seat]) if fits(room, t)]


def pts(hand):
    return sum(a + b for a, b in hand)


# ----------------------------- Regras -----------------------------
def deal(room):
    n = room["n"]
    tiles = all_tiles()
    RNG.shuffle(tiles)
    room["hands"] = [sorted(tiles[i * PECAS_POR_JOGADOR:(i + 1) * PECAS_POR_JOGADOR]) for i in range(n)]
    room["boneyard"] = tiles[n * PECAS_POR_JOGADOR:]   # 1x1: sobram 14 · 2x2: sobra 0
    room["chain"] = []
    room["origin"] = 0
    room["last_action"] = None
    room["lacks"] = [set() for _ in range(n)]   # números que cada um mostrou não ter (passou/comprou)
    room["passes"] = 0
    room["round_result"] = None
    room["last_play"] = None
    room["last_bought"] = {}
    room["round_id"] += 1

    if room["new_partida"]:
        # 1ª mão da partida: começa quem tem a maior carroça (normalmente a de sena 6|6)
        starter, req = None, None
        for d in range(6, -1, -1):
            for s in range(n):
                if (d, d) in room["hands"][s]:
                    starter, req = s, (d, d)
                    break
            if starter is not None:
                break
        if starter is None:  # raríssimo no 1x1: ninguém tem carroça
            _, req, starter = max((a + b, (a, b), s) for s in range(n) for (a, b) in room["hands"][s])
        room["new_partida"] = False
    else:
        # quem bateu (ou venceu o trancado) começa com a peça que quiser
        starter = room["last_winner"] if room["last_winner"] is not None else (room["last_starter"] + 1) % n
        req = None

    room["turn"] = starter
    room["last_starter"] = starter
    room["required"] = req
    room["state"] = "playing"
    room["events"].append({"type": "deal", "starter": starter, "required": req})


def must_pass(room, s=None):
    s = room["turn"] if s is None else s
    return room["state"] == "playing" and not playable_idx(room, s) and not room["boneyard"]


def resolve_turn(room):
    """O passe não é mais instantâneo: o motor faz um passe de cada vez, com pausa (TEMPO_PASSE),
    para todo mundo ver quem passou."""
    return


def do_pass(room, s):
    if not must_pass(room, s) or room["turn"] != s:
        return
    e = ends(room)
    if e:
        room["lacks"][s] |= {e[0], e[1]}
    room["passes"] += 1
    room["events"].append({"type": "pass", "seat": s})
    room["last_action"] = {"type": "pass", "seat": s}
    bot_say(room, s, "passou", 0.3)
    if room["passes"] >= room["n"]:
        finish_trancado(room)
        return
    room["turn"] = (s + 1) % room["n"]


def do_play(room, seat, idx, side):
    if room["state"] != "playing" or room["turn"] != seat:
        return "Não é a sua vez"
    hand = room["hands"][seat]
    if not isinstance(idx, int) or not 0 <= idx < len(hand):
        return "Peça inválida"
    t = hand[idx]
    if room["required"] is not None and tuple(t) != tuple(room["required"]):
        r = room["required"]
        return f"A primeira peça tem que ser a {r[0]}|{r[1]}"
    ch = room["chain"]
    a, b = t
    if not ch:
        ch.append((a, b))
        side = "C"
    else:
        L, R = ch[0][0], ch[-1][1]
        can_l, can_r = L in t, R in t
        if side == "L" and not can_l:
            side = None
        elif side == "R" and not can_r:
            side = None
        elif side not in ("L", "R"):
            side = "R" if can_r else ("L" if can_l else None)
        if side is None:
            return "Essa peça não encaixa aí"
        if side == "L":
            ch.insert(0, (a, b) if b == L else (b, a))
            room["origin"] += 1
        else:
            ch.append((a, b) if a == R else (b, a))
    hand.pop(idx)
    room["required"] = None
    room["passes"] = 0
    room["last_bought"].pop(seat, None)
    room["last_play"] = {"seat": seat, "tile": t, "side": side}
    room["events"].append({"type": "play", "seat": seat, "tile": t})
    room["last_action"] = {"type": "play", "seat": seat, "tile": t}
    if not hand:
        finish_round(room, seat, "batida", tile=t)
        return None
    room["turn"] = (seat + 1) % room["n"]
    resolve_turn(room)
    return None


def do_buy(room, seat, idx):
    if room["state"] != "playing" or room["turn"] != seat:
        return "Não é a sua vez"
    if playable_idx(room, seat):
        return "Você tem peça pra jogar!"
    bone = room["boneyard"]
    if not bone:
        return "O monte acabou"
    # o monte é embaralhado de novo a cada compra: a posição tocada não diz nada sobre a pedra
    if not (room["seats"][seat] or {}).get("owner"):
        RNG.shuffle(bone)
    if not isinstance(idx, int) or not 0 <= idx < len(bone):
        idx = RNG.randrange(len(bone))
    t = bone.pop(idx)
    room["hands"][seat].append(t)
    room["hands"][seat].sort()
    room["last_bought"][seat] = t
    e = ends(room)
    if e:
        room["lacks"][seat] = {e[0], e[1]}   # comprou: não tinha essas pontas (o resto ele pode ter pego no monte)
    room["events"].append({"type": "buy", "seat": seat, "left": len(bone)})
    if not playable_idx(room, seat) and not bone:
        resolve_turn(room)  # comprou tudo e ainda não encaixa: passa
    return None


def finish_trancado(room):
    p = [pts(h) for h in room["hands"]]
    team_pts = [0, 0]
    for s, v in enumerate(p):
        team_pts[team_of(s)] += v
    if team_pts[0] == team_pts[1]:
        finish_round(room, None, "trancado", seat_pts=p, team_pts=team_pts)
    else:
        team = 0 if team_pts[0] < team_pts[1] else 1
        winner = min((s for s in range(room["n"]) if team_of(s) == team), key=lambda s: p[s])
        finish_round(room, winner, "trancado", seat_pts=p, team_pts=team_pts)


def finish_round(room, winner, kind, tile=None, seat_pts=None, team_pts=None):
    if seat_pts is None:
        seat_pts = [pts(h) for h in room["hands"]]
        team_pts = [0, 0]
        for s, v in enumerate(seat_pts):
            team_pts[team_of(s)] += v
    team = team_of(winner) if winner is not None else None
    res = {
        "kind": kind, "seat": winner, "team": team,
        "carroca": bool(tile and tile[0] == tile[1]), "tile": tile,
        "pts": seat_pts, "teamPts": team_pts,
        "hands": [list(h) for h in room["hands"]],
        "partidaWon": False, "champion": None,
    }
    room["last_winner"] = winner
    if team is not None:
        room["maos"][team] += 1
        res["maosFinal"] = room["maos"][:]
        if room["maos"][team] >= MAOS_PARA_PARTIDA:
            room["partidas"][team] += 1
            res["partidaWon"] = True
            room["maos"] = [0, 0]
            room["new_partida"] = True
            if room["partidas"][team] >= PARTIDAS_PARA_QUEDA:
                res["champion"] = team
                room["champion"] = team
    else:
        res["maosFinal"] = room["maos"][:]
    room["round_result"] = res
    room["events"].append({"type": "round", "kind": kind, "seat": winner})
    if res["champion"] is not None:
        room["state"] = "match_over"
    else:
        room["state"] = "round_over"
        room["next_at"] = time.time() + TEMPO_ENTRE_MAOS
        socketio.start_background_task(next_round_later, room["code"], room["round_id"])


def next_round_later(code, round_id):
    socketio.sleep(TEMPO_ENTRE_MAOS)
    with LOCK:
        room = ROOMS.get(code)
        if not room or room["state"] != "round_over" or room["round_id"] != round_id:
            return
        deal(room)
        resolve_turn(room)
        broadcast(room)


def reset_match(room):
    room["maos"] = [0, 0]
    room["partidas"] = [0, 0]
    room["champion"] = None
    room["new_partida"] = True
    room["last_winner"] = None
    deal(room)
    resolve_turn(room)


# ----------------------------- Robô -----------------------------
def is_bot(room, i):
    s = room["seats"][i]
    return bool(s and s.get("bot"))


def humans_online(room):
    return any(s and not s.get("bot") and s["connected"] for s in room["seats"])


def bot_name(room):
    used = {s["name"] for s in room["seats"] if s}
    livres = [n for n in NOMES_ROBO if n not in used]
    return livres[0] if livres else "Robô " + str(RNG.randint(10, 99))


def make_bot(room, prev_token=None):
    return {"token": "bot-" + secrets.token_hex(4), "name": bot_name(room), "sid": None,
            "connected": True, "bot": True, "prev_token": prev_token}


def bot_say(room, seat, kind, chance):
    if is_bot(room, seat) and RNG.random() < chance:
        room["events"].append({"type": "chat", "seat": seat, "kind": "msg", "text": RNG.choice(FALAS_ROBO[kind])})


NIVEIS = {"facil": "Fácil", "medio": "Médio", "dificil": "Difícil"}
ALL_TILES = [(a, b) for a in range(7) for b in range(a, 7)]


def move_options(room, s):
    """Todas as jogadas possíveis: (índice, lado, pedra, pontas que ficam)."""
    hand = room["hands"][s]
    e = ends(room)
    out = []
    for i in playable_idx(room, s):
        t = hand[i]
        options = ["C"] if e is None else [sd for sd, v in (("L", e[0]), ("R", e[1])) if v in t]
        if e is not None and e[0] == e[1]:
            options = options[:1]
        for sd in options:
            if e is None:
                new_ends = (t[0], t[1])
            else:
                v = e[0] if sd == "L" else e[1]
                o = t[1] if t[0] == v else t[0]
                new_ends = (o, e[1]) if sd == "L" else (e[0], o)
            out.append((i, sd, t, new_ends))
    return out


def score_simple(room, s, i, t, new_ends):
    """Base (nível fácil): livra pedras pesadas/carroças e deixa pontas que ela consegue jogar."""
    rest = [x for j, x in enumerate(room["hands"][s]) if j != i]
    sc = t[0] + t[1] + (8 if t[0] == t[1] else 0)
    sc += 3 * sum(1 for x in rest if new_ends[0] in x or new_ends[1] in x)
    return sc, rest


def score_hard(room, s, i, t, new_ends, rest):
    """Nível difícil: conta pedras, usa os passes dos outros, protege a parceira e pensa no trancado."""
    n = room["n"]
    nxt = (s + 1) % n
    partner = (s + 2) % n if n == 4 else None
    seen = {tuple(sorted(x)) for x in room["chain"]} | {tuple(sorted(t))} | {tuple(sorted(x)) for x in rest}
    unknown = [x for x in ALL_TILES if x not in seen]           # pedras que podem estar com os outros/no monte
    cnt = lambda v: sum(1 for x in unknown if v in x)
    vals = set(new_ends)
    sc = 0.0
    # 1) prender o próximo adversário
    lack = room["lacks"][nxt]
    can_next = [v for v in vals if v not in lack and cnt(v) > 0]
    if not can_next:
        sc += 14 if not room["boneyard"] else 6           # ele vai passar (ou ter que comprar)
    else:
        sc -= 9 * sum(cnt(v) for v in can_next) / max(1, len(unknown))
    if len(room["hands"][nxt]) <= 2 and can_next:
        sc -= 8 * (3 - len(room["hands"][nxt]))           # adversário quase batendo: segura ele
    # 2) não prender a parceira (2x2)
    if partner is not None:
        lp = room["lacks"][partner]
        if any(v not in lp and cnt(v) > 0 for v in vals):
            sc += 3
        else:
            sc -= 5
        if len(room["hands"][partner]) <= 2 and any(v not in lp and cnt(v) > 0 for v in vals):
            sc += 6                                         # parceira quase batendo: abre caminho
    # 3) ser "dona" do número: segurar pontas que só ela tem
    for v in vals:
        mine = sum(1 for x in rest if v in x)
        if mine and cnt(v) == 0:
            sc += 4                                         # só ela tem esse número
    # 4) preparar a batida
    if len(rest) == 1 and (new_ends[0] in rest[0] or new_ends[1] in rest[0]):
        sc += 12
    # 5) trancado: só tranca se estiver ganhando nos pontos
    if all(cnt(v) == 0 for v in vals) and not any(v in x for x in rest for v in vals):
        avg = sum(a + b for a, b in unknown) / len(unknown) if unknown else 0
        opp = [j for j in range(n) if team_of(j) != team_of(s)]
        opp_est = sum(len(room["hands"][j]) for j in opp) * avg
        my_est = pts(rest) + (len(room["hands"][partner]) * avg if partner is not None else 0)
        sc += 30 if my_est < opp_est - 2 else -30
    return sc


def choose_move(room, s):
    level = room.get("level", "medio")
    best = None
    for i, sd, t, new_ends in move_options(room, s):
        base, rest = score_simple(room, s, i, t, new_ends)
        if level == "facil":
            sc = base + RNG.random() * 9                    # erra bastante de propósito
        elif level == "medio":
            sc = base + RNG.random() * 2
            if not any(v not in room["lacks"][(s + 1) % room["n"]] for v in set(new_ends)):
                sc += 8                                     # percebe quem passou e tenta prender
        else:
            sc = base * 0.6 + score_hard(room, s, i, t, new_ends, rest) + RNG.random() * 0.3
        if best is None or sc > best[0]:
            best = (sc, i, sd)
    return best[1], (None if best[2] == "C" else best[2])


def bot_act(room, s, full=False):
    """Uma ação da robô (comprar uma pedra ou jogar). full=True faz a vez inteira (usado no estouro de tempo)."""
    while room["state"] == "playing" and room["turn"] == s:
        before = len(room["events"])
        if playable_idx(room, s):
            idx, side = choose_move(room, s)
            tile = room["hands"][s][idx]
            do_play(room, s, idx, side)
            if room["state"] != "playing" and room["round_result"] and room["round_result"]["seat"] == s:
                bot_say(room, s, "bateu", 0.6)
            elif tile[0] == tile[1]:
                bot_say(room, s, "carroca", 0.25)
        elif room["boneyard"]:
            do_buy(room, s, RNG.randrange(len(room["boneyard"])))
        else:
            return  # sem pedra: o motor faz o passe com pausa
        for ev in room["events"][before:]:
            if ev.get("type") == "pass":
                bot_say(room, ev["seat"], "passou", 0.3)
            if ev.get("type") == "round" and ev.get("seat") is not None:
                for i in range(room["n"]):
                    if team_of(i) != team_of(ev["seat"]):
                        bot_say(room, i, "perdeu", 0.15)
        if not full:
            return


def kick_to_bot(room, s, quicado=True):
    """Tira o jogador da cadeira e coloca uma robô no lugar (com as mesmas pedras)."""
    seat = room["seats"][s]
    if not seat or seat.get("bot"):
        return
    sid = seat["sid"]
    if sid:
        if quicado:
            socketio.emit("kicked", {"msg": "Você foi quicado da mesa por ficar sem jogar 🦵"}, to=sid)
        SIDS.pop(sid, None)
        try:
            leave_room(room["code"], sid=sid, namespace="/")
        except Exception:
            pass
    bot = make_bot(room, prev_token=seat["token"])
    room["seats"][s] = bot
    room["strikes"].pop(s, None)
    room["turn_key"] = None
    room["events"].append({"type": "kicked" if quicado else "left", "seat": s, "name": seat["name"], "bot": bot["name"]})


def on_timeout(room, s):
    room["strikes"][s] = room["strikes"].get(s, 0) + 1
    n = room["strikes"][s]
    room["events"].append({"type": "timeout", "seat": s, "strikes": n, "max": QUICAR_APOS})
    bot_act(room, s, full=True)  # a robô joga por ele
    if n >= QUICAR_APOS:
        kick_to_bot(room, s)


def touch_turn(room):
    """Liga o relógio quando muda a vez (ou depois de uma compra)."""
    if room["state"] != "playing":
        room["turn_key"] = None
        return
    s = room["turn"]
    key = (room["round_id"], s, len(room["chain"]), len(room["boneyard"]))
    old = room["turn_key"]
    if key == old:
        return
    room["turn_key"] = key
    now = time.time()
    seat = room["seats"][s]
    same_turn = old is not None and old[:3] == key[:3]   # mesma vez, só comprou
    if must_pass(room):
        room["deadline"] = now + TEMPO_PASSE
        room["turn_total"] = 0
        socketio.start_background_task(wake_turn, room["code"], key, TEMPO_PASSE)
    elif seat and seat.get("bot"):
        room["deadline"] = now + (RNG.uniform(0.6, 1.0) if same_turn else RNG.uniform(1.4, 2.8))
        room["turn_total"] = 0
        socketio.start_background_task(wake_turn, room["code"], key, room["deadline"] - now)
    elif same_turn:
        room["deadline"] = max(room["deadline"], now + 12)
    else:
        t = TEMPO_JOGADA if seat and seat["connected"] else TEMPO_OFFLINE
        room["deadline"] = now + t
        room["turn_total"] = t


# "Motor" das robôs e do relógio. Roda em segundo plano; se cair, é religado sozinho.
TICK = {"beat": 0.0, "spawned": 0.0, "errors": 0, "last_error": ""}


def run_turn(room):
    """Executa a jogada da robô (ou o estouro de tempo) se já passou da hora."""
    if room["state"] != "playing" or not humans_online(room) or time.time() < room["deadline"]:
        return
    s = room["turn"]
    if not room["seats"][s]:
        return
    try:
        if must_pass(room, s):
            do_pass(room, s)
        elif is_bot(room, s):
            bot_act(room, s)
        else:
            on_timeout(room, s)
    except Exception as e:  # nunca deixa a mesa travada: joga qualquer pedra válida
        TICK["errors"] += 1
        TICK["last_error"] = repr(e)
        app.logger.exception("erro na jogada automática")
        room["deadline"] = time.time() + 1
        if room["state"] == "playing" and room["turn"] == s:
            pl = playable_idx(room, s)
            if pl:
                do_play(room, s, pl[0], None)
            elif room["boneyard"]:
                do_buy(room, s, 0)
    broadcast(room)


def ticker():
    while True:
        socketio.sleep(0.4)
        TICK["beat"] = time.time()
        try:
            with LOCK:
                for room in list(ROOMS.values()):
                    try:
                        run_turn(room)
                    except Exception as e:
                        TICK["errors"] += 1
                        TICK["last_error"] = repr(e)
                        app.logger.exception("erro no motor")
        except Exception as e:
            TICK["errors"] += 1
            TICK["last_error"] = repr(e)


def ensure_ticker():
    now = time.time()
    if now - TICK["beat"] > 3 and now - TICK["spawned"] > 5:
        TICK["spawned"] = now
        socketio.start_background_task(ticker)


def wake_turn(code, key, delay):
    """Despertador de reserva: cada vez de robô tem o seu, mesmo se o motor estiver parado."""
    socketio.sleep(delay + 0.15)
    with LOCK:
        room = ROOMS.get(code)
        if room and room["turn_key"] == key:
            run_turn(room)


# ----------------------------- Estado p/ clientes -----------------------------
def public_seat(room, i):
    s = room["seats"][i]
    if not s:
        return None
    d = {"name": s["name"], "online": s["connected"], "team": team_of(i), "bot": bool(s.get("bot"))}
    if room["state"] != "lobby":
        d["count"] = len(room["hands"][i])
    return d


def state_for(room, token):
    me = seat_of(room, token)
    st = room["state"]
    d = {
        "code": room["code"], "n": room["n"], "state": st, "me": me, "locked": bool(room["password"]),
        "level": room.get("level", "medio"),
        "seats": [public_seat(room, i) for i in range(room["n"])],
        "maos": room["maos"], "partidas": room["partidas"],
        "metaMaos": MAOS_PARA_PARTIDA, "metaPartidas": PARTIDAS_PARA_QUEDA,
    }
    if st != "lobby":
        d.update(
            chain=room["chain"], origin=room.get("origin", 0), turn=room["turn"], boneyard=len(room["boneyard"]),
            passing=must_pass(room), lastAction=room.get("last_action"),
            required=room["required"], lastPlay=room["last_play"], roundId=room["round_id"],
            result=room["round_result"], champion=room["champion"],
            nextIn=max(0, round(room["next_at"] - time.time())) if st == "round_over" else 0,
            turnLeft=max(0.0, room["deadline"] - time.time()) if st == "playing" and not is_bot(room, room["turn"]) and not must_pass(room) else 0,
            turnTotal=room["turn_total"],
        )
        if me is not None:
            my_turn = st == "playing" and room["turn"] == me
            pl = playable_idx(room, me) if my_turn else []
            d["hand"] = room["hands"][me]
            d["playable"] = pl
            d["mustBuy"] = my_turn and not pl and len(room["boneyard"]) > 0
            d["newTile"] = room["last_bought"].get(me)
            if room["seats"][me].get("owner"):
                d["spy"] = {"hands": [h if i != me else None for i, h in enumerate(room["hands"])],
                            "boneyard": room["boneyard"]}
    return d


def broadcast(room):
    room["last_seen"] = time.time()
    ensure_ticker()
    touch_turn(room)
    events, room["events"] = room["events"], []
    for s in room["seats"]:
        if s and s["connected"] and s["sid"]:
            socketio.emit("state", state_for(room, s["token"]), to=s["sid"])
    for ev in events:
        socketio.emit("evt", ev, to=room["code"])


def current(sid):
    info = SIDS.get(sid)
    if not info:
        return None, None, None
    code, token = info
    room = ROOMS.get(code)
    if not room:
        return None, None, None
    return room, token, seat_of(room, token)


# ----------------------------- Socket handlers -----------------------------
def seat_player(room, token, name, sid):
    seat = seat_of(room, token)
    if seat is None:
        seats = room["seats"]
        mine = [i for i, s in enumerate(seats) if s and s.get("bot") and s.get("prev_token") == token]
        free = [i for i, s in enumerate(seats) if s is None]
        if room["state"] != "lobby" and mine:
            seat = mine[0]                      # voltou: pega de volta a cadeira que a robô estava cuidando
        elif free:
            seat = free[0]
        elif room["state"] != "lobby":
            # jogo rolando: assume a cadeira de quem caiu, ou de uma robô
            off = [i for i, s in enumerate(seats) if s and not s.get("bot") and not s["connected"]]
            bots = [i for i, s in enumerate(seats) if s and s.get("bot")]
            if not (off or bots):
                return None
            seat = (off or bots)[0]
        else:
            return None
        room["strikes"].pop(seat, None)
        room["turn_key"] = None
        room["seats"][seat] = {"token": token, "name": name, "sid": sid, "connected": True}
        room["events"].append({"type": "join", "name": name})
    else:
        s = room["seats"][seat]
        s.update(sid=sid, connected=True, name=name)
    return seat


@socketio.on("create")
def on_create(data):
    data = data or {}
    n = 4 if data.get("mode") == 4 else 2
    token = str(data.get("token") or "")[:64]
    if not token:
        return emit("err", {"msg": "Recarregue a página"})
    with LOCK:
        code = new_code()
        name = clean_name(data.get("name"))
        password = str(data.get("password") or "").strip()[:20]
        room = make_room(code, n, password, name)
        ROOMS[code] = room
        OWNER_FLAG[request.sid] = is_owner(data.get("name"))
        _join(room, token, name, password)


@socketio.on("join")
def on_join(data):
    data = data or {}
    code = str(data.get("code") or "").strip().upper()
    token = str(data.get("token") or "")[:64]
    with LOCK:
        room = ROOMS.get(code)
        if not room:
            return emit("err", {"msg": "Sala não encontrada 🤔", "noRoom": True})
        OWNER_FLAG[request.sid] = is_owner(data.get("name"))
        _join(room, token, clean_name(data.get("name")), str(data.get("password") or "").strip())


@socketio.on("list")
def on_list():
    """Salas abertas no lobby, com cadeira livre."""
    with LOCK:
        out = []
        for r in ROOMS.values():
            if r["state"] != "lobby" or r["private"] or not humans_online(r):
                continue
            players = sum(1 for s in r["seats"] if s)
            if players >= r["n"]:
                continue
            out.append({"code": r["code"], "owner": r["owner"], "n": r["n"],
                        "players": players, "locked": bool(r["password"])})
        out.sort(key=lambda x: x["code"])
    emit("rooms", out[:30])


def _join(room, token, name, password=""):
    sid = request.sid
    if seat_of(room, token) is None and room["password"] and password != room["password"]:
        return emit("err", {"msg": "Senha incorreta 🔒" if password else "Essa sala tem senha 🔒",
                            "needPass": True, "code": room["code"]})
    old = SIDS.get(sid)
    if old and old[0] != room["code"]:
        leave_room(old[0])
    seat = seat_player(room, token, name, sid)
    if seat is None:
        return emit("err", {"msg": "Sala cheia 😬", "noRoom": True})
    room["seats"][seat]["owner"] = OWNER_FLAG.get(sid, False)
    SIDS[sid] = (room["code"], token)
    join_room(room["code"])
    emit("joined", {"code": room["code"]})
    broadcast(room)


@socketio.on("sit")
def on_sit(data):
    with LOCK:
        room, token, seat = current(request.sid)
        if not room or seat is None or room["state"] != "lobby":
            return
        to = (data or {}).get("seat")
        if not isinstance(to, int) or not 0 <= to < room["n"] or room["seats"][to] is not None:
            return
        room["seats"][to], room["seats"][seat] = room["seats"][seat], None
        broadcast(room)


@socketio.on("solo")
def on_solo(data):
    """Treino contra a robô: 1x1 (você x robô) ou 2x2 (você + robô x 2 robôs)."""
    data = data or {}
    n = 4 if data.get("mode") == 4 else 2
    token = str(data.get("token") or "")[:64]
    if not token:
        return emit("err", {"msg": "Recarregue a página"})
    with LOCK:
        code = new_code()
        name = clean_name(data.get("name"))
        room = make_room(code, n, "", name)
        room["private"] = True
        if data.get("level") in NIVEIS:
            room["level"] = data["level"]
        ROOMS[code] = room
        seat_player(room, token, name, request.sid)
        room["seats"][0]["owner"] = is_owner(data.get("name"))
        room["events"].clear()
        for i in range(1, n):
            room["seats"][i] = make_bot(room)
        SIDS[request.sid] = (code, token)
        join_room(code)
        emit("joined", {"code": code})
        reset_match(room)
        broadcast(room)


@socketio.on("addbots")
def on_addbots():
    with LOCK:
        room, token, seat = current(request.sid)
        if not room or seat is None or room["state"] != "lobby":
            return
        for i, s in enumerate(room["seats"]):
            if s is None:
                room["seats"][i] = make_bot(room)
        broadcast(room)


@socketio.on("setlevel")
def on_setlevel(data):
    with LOCK:
        room, token, seat = current(request.sid)
        lv = (data or {}).get("level")
        if not room or seat is None or room["state"] != "lobby" or lv not in NIVEIS:
            return
        room["level"] = lv
        broadcast(room)


@socketio.on("removebot")
def on_removebot(data):
    with LOCK:
        room, token, seat = current(request.sid)
        i = (data or {}).get("seat")
        if not room or seat is None or room["state"] != "lobby" or not isinstance(i, int) or not 0 <= i < room["n"]:
            return
        if is_bot(room, i):
            room["seats"][i] = None
            broadcast(room)


@socketio.on("start")
def on_start():
    with LOCK:
        room, token, seat = current(request.sid)
        if not room or seat is None or room["state"] != "lobby":
            return
        if any(s is None or not s["connected"] for s in room["seats"]):
            return emit("err", {"msg": "Esperando todo mundo sentar 🪑"})
        reset_match(room)
        broadcast(room)


@socketio.on("play")
def on_play(data):
    data = data or {}
    with LOCK:
        room, token, seat = current(request.sid)
        if not room or seat is None:
            return
        err = do_play(room, seat, data.get("idx"), data.get("side"))
        if not err:
            room["strikes"].pop(seat, None)
        if err:
            emit("err", {"msg": err})
        broadcast(room)


@socketio.on("buy")
def on_buy(data):
    with LOCK:
        room, token, seat = current(request.sid)
        if not room or seat is None:
            return
        err = do_buy(room, seat, (data or {}).get("idx"))
        if not err:
            room["strikes"].pop(seat, None)
        if err:
            emit("err", {"msg": err})
        broadcast(room)


@socketio.on("newmatch")
def on_newmatch():
    with LOCK:
        room, token, seat = current(request.sid)
        if not room or seat is None or room["state"] != "match_over":
            return
        reset_match(room)
        broadcast(room)


@socketio.on("chat")
def on_chat(data):
    data = data or {}
    with LOCK:
        room, token, seat = current(request.sid)
        if not room or seat is None:
            return
        now = time.time()
        if now - room["chat_at"].get(token, 0) < 0.8:
            return
        room["chat_at"][token] = now
        kind = "emoji" if data.get("kind") == "emoji" else "msg"
        text = str(data.get("text") or "").strip()[:8 if kind == "emoji" else 70]
        if not text:
            return
        socketio.emit("evt", {"type": "chat", "seat": seat, "kind": kind, "text": text}, to=room["code"])


@socketio.on("leave")
def on_leave():
    with LOCK:
        room, token, seat = current(request.sid)
        SIDS.pop(request.sid, None)
        if not room:
            return
        leave_room(room["code"])
        if seat is not None:
            name = room["seats"][seat]["name"]
            if room["state"] == "lobby":
                room["seats"][seat] = None
                room["events"].append({"type": "left", "name": name})
            else:
                room["seats"][seat]["sid"] = None
                kick_to_bot(room, seat, quicado=False)  # a robô assume e o jogo continua
        broadcast(room)


@socketio.on("disconnect")
def on_disconnect(*args):
    OWNER_FLAG.pop(request.sid, None)
    with LOCK:
        info = SIDS.pop(request.sid, None)
        if not info:
            return
        room = ROOMS.get(info[0])
        if not room:
            return
        seat = seat_of(room, info[1])
        if seat is None or room["seats"][seat]["sid"] != request.sid:
            return
        room["seats"][seat]["connected"] = False
        room["seats"][seat]["sid"] = None
        if room["state"] == "playing" and room["turn"] == seat:
            room["deadline"] = min(room["deadline"], time.time() + TEMPO_OFFLINE)
        if room["state"] == "lobby":
            socketio.start_background_task(free_lobby_seat, room["code"], info[1])
        broadcast(room)


def free_lobby_seat(code, token):
    socketio.sleep(LOBBY_GRACE)
    with LOCK:
        room = ROOMS.get(code)
        if not room or room["state"] != "lobby":
            return
        seat = seat_of(room, token)
        if seat is not None and not room["seats"][seat]["connected"]:
            room["seats"][seat] = None
            broadcast(room)


def sweeper():
    while True:
        socketio.sleep(120)
        with LOCK:
            now = time.time()
            for code in list(ROOMS):
                r = ROOMS[code]
                if not humans_online(r) and now - r["last_seen"] > (300 if r["private"] else 1800):
                    del ROOMS[code]


socketio.start_background_task(sweeper)
ensure_ticker()


# ----------------------------- Rotas -----------------------------
@app.route("/")
def index():
    return render_template("index.html")


MUSIC_DIR = os.path.join(app.static_folder, "musica")


@app.route("/musicas")
def musicas():
    """Lista as músicas colocadas em static/musica (mp3, ogg, m4a)."""
    try:
        files = sorted(f for f in os.listdir(MUSIC_DIR) if f.lower().endswith((".mp3", ".ogg", ".m4a")))
    except FileNotFoundError:
        files = []
    return {"musicas": ["/static/musica/" + f for f in files]}


@app.route("/manifest.webmanifest")
def manifest():
    data = {
        "name": "Dominó Brasileiro", "short_name": "Dominó", "lang": "pt-BR",
        "start_url": "/", "scope": "/", "display": "fullscreen",
        "display_override": ["fullscreen", "standalone"], "orientation": "any",
        "background_color": "#0a3320", "theme_color": "#0a3320",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }
    from flask import jsonify
    resp = jsonify(data)
    resp.headers["Content-Type"] = "application/manifest+json"
    return resp


@app.route("/sw.js")
def service_worker():
    # service worker mínimo (permite "instalar" o jogo); não guarda cache, sempre pega a versão nova
    js = "self.addEventListener('install',e=>self.skipWaiting());" \
         "self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));" \
         "self.addEventListener('fetch',()=>{});"
    return app.response_class(js, mimetype="application/javascript", headers={"Cache-Control": "no-cache"})


@app.route("/health")
def health():
    import sys
    return {"ok": True, "salas": len(ROOMS), "motor_ok": time.time() - TICK["beat"] < 3,
            "motor_ultimo_sinal_seg": round(time.time() - TICK["beat"], 1),
            "erros": TICK["errors"], "ultimo_erro": TICK["last_error"], "python": sys.version.split()[0]}


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    socketio.run(app, host="0.0.0.0", port=port, debug=False, allow_unsafe_werkzeug=True)
