"""Run Stockfish over every game that hasn't been analyzed yet.

Reads  work/pgns.jsonl          (written by fetch-games.mjs: one {"id","c","pgn"} per line)
Writes site/data/analysis.json  ({"engine", "depth", "games": {id: {...}}})

Classification and accuracy follow Lichess's published approach: each move is
judged by how much it drops the mover's winning chances, computed from the
engine's evaluation before and after the move.

Env: STOCKFISH (engine path), DEPTH (default 12), TIME_BUDGET_MIN (default 40),
     WORKERS (default: CPU count).
"""
import io
import json
import math
import os
import shutil
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait

import chess
import chess.engine
import chess.pgn

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PGNS = os.path.join(ROOT, "work", "pgns.jsonl")
OUT = os.path.join(ROOT, "site", "data", "analysis.json")
ENGINE = os.environ.get("STOCKFISH") or shutil.which("stockfish") or "/usr/games/stockfish"
DEPTH = int(os.environ.get("DEPTH", "12"))
BUDGET = float(os.environ.get("TIME_BUDGET_MIN", "40")) * 60
WORKERS = int(os.environ.get("WORKERS", str(os.cpu_count() or 2)))
CAP = 1000  # centipawns; mates count as +/-10 pawns
PIECE = {chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}
VERSION = 2  # bump when the per-game fields change; older entries are redone, newest first

# One Stockfish process per worker thread; the engines do the heavy work.
_local = threading.local()
_engines = []
_lock = threading.Lock()


def _engine():
    if not hasattr(_local, "engine"):
        e = chess.engine.SimpleEngine.popen_uci(ENGINE)
        e.configure({"Threads": 1, "Hash": 64})
        _local.engine = e
        with _lock:
            _engines.append(e)
    return _local.engine


def wc(cp):
    """Winning chances in [-1, 1] for a centipawn score (Lichess formula)."""
    return 2 / (1 + math.exp(-0.00368208 * cp)) - 1


def move_accuracy(win_before, win_after):
    """Lichess per-move accuracy from win% (0-100) before and after."""
    a = 103.1668 * math.exp(-0.04354 * max(0.0, win_before - win_after)) - 3.1669 + 1
    return max(0.0, min(100.0, a))


def game_accuracy(win_pcts, moves):
    """Lichess game accuracy: average of a volatility-weighted mean and a
    harmonic mean of one side's per-move accuracies.
    win_pcts: White's win% for every position (initial included).
    moves: (is_mine, accuracy) for every move, in order."""
    out = {}
    ws = max(2, min(8, len(moves) // 10))
    windows = [win_pcts[:ws]] * (ws - 2) + [win_pcts[i:i + ws] for i in range(len(win_pcts) - ws + 1)]
    weights = [max(0.5, min(12.0, statistics.pstdev(w))) for w in windows]
    for who in (True, False):
        pairs = [(a, w) for (mine, a), w in zip(moves, weights) if mine == who]
        if not pairs:
            out[who] = None
            continue
        weighted = sum(a * w for a, w in pairs) / sum(w for _, w in pairs)
        harmonic = len(pairs) / sum(1 / max(a, 1.0) for a, _ in pairs)
        out[who] = round((weighted + harmonic) / 2, 1)
    return out


def evaluate(board):
    info = _engine().analyse(board, chess.engine.Limit(depth=DEPTH))
    cp = info["score"].white().score(mate_score=CAP)
    return max(-CAP, min(CAP, cp))


def phase(board, ply):
    if ply < 20:
        return "opening"
    material = sum(PIECE.get(p.piece_type, 0) for p in board.piece_map().values())
    return "endgame" if material <= 26 else "middlegame"


def see(board, square, by):
    """Static exchange: material `by` wins by capturing on `square`, both sides
    choosing the cheapest legal capture each time and stopping when it stops paying."""
    target = board.piece_at(square)
    if target is None or target.color == by:
        return 0
    b = board.copy(stack=False)
    if b.turn != by:
        b.push(chess.Move.null())
    captures = [m for m in b.legal_moves if m.to_square == square]
    if not captures:
        return 0
    m = min(captures, key=lambda m: (VALUE[b.piece_type_at(m.from_square)], m.promotion is None))
    b.push(m)
    return max(0, VALUE[target.piece_type] - see(b, square, not by))


def hanging(board, color):
    """Biggest material loss `color` faces on any one of its pieces (pawns and king excluded)."""
    worst = 0
    for sq, piece in board.piece_map().items():
        if piece.color == color and piece.piece_type not in (chess.PAWN, chess.KING):
            worst = max(worst, see(board, sq, not color))
    return worst


def is_sacrifice(board_before, move):
    """The move leaves material en prise: at least two points more than the
    mover had hanging before, net of anything the move itself captured."""
    mover = board_before.turn
    captured = board_before.piece_at(move.to_square)
    gained = VALUE[captured.piece_type] if captured else (1 if board_before.is_en_passant(move) else 0)
    before = hanging(board_before, mover)
    after_board = board_before.copy(stack=False)
    after_board.push(move)
    if after_board.is_checkmate():
        return False
    return hanging(after_board, mover) - before - gained >= 2


def analyze(game_rec):
    gid, me = game_rec["id"], chess.WHITE if game_rec["c"] == "w" else chess.BLACK
    game = chess.pgn.read_game(io.StringIO(game_rec["pgn"]))
    board = game.board()
    nodes = list(game.mainline())
    evals = [evaluate(board)]
    meta = []
    for node in nodes:
        meta.append((board.turn, phase(board, len(meta)), board.san(node.move), node.clock(), is_sacrifice(board, node.move)))
        board.push(node.move)
        evals.append(evaluate(board))

    side = {True: {"b": 0, "m": 0, "i": 0}, False: {"b": 0, "m": 0, "i": 0}}
    accs = []
    my_blunders = {"opening": 0, "middlegame": 0, "endgame": 0}
    low_clock_blunders = 0
    first_blunder = None
    worst = None
    brilliant, opp_brilliant = [], 0
    for ply, (turn, ph, san, clk, sac) in enumerate(meta):
        sign = 1 if turn == chess.WHITE else -1
        before, after = sign * evals[ply], sign * evals[ply + 1]
        drop = wc(before) - wc(after)
        s = side[turn == me]
        accs.append((turn == me, move_accuracy(50 + 50 * wc(before), 50 + 50 * wc(after))))
        kind = "b" if drop >= 0.3 else "m" if drop >= 0.2 else "i" if drop >= 0.1 else None
        if kind:
            s[kind] += 1
        if turn == me and kind == "b":
            my_blunders[ph] += 1
            if clk is not None and clk < 30:
                low_clock_blunders += 1
        if kind == "b" and first_blunder is None:
            first_blunder = "me" if turn == me else "opp"
        # Brilliant (an approximation of chess.com's): a piece sacrifice that is
        # still the engine's choice, played when not already winning easily,
        # that leaves the mover no worse than roughly equal.
        if sac and drop <= 0.03 and wc(before) < 0.75 and after >= -50:
            if turn == me:
                brilliant.append({"ply": ply + 1, "san": san, "after": after})
            else:
                opp_brilliant += 1
        if turn == me and (worst is None or drop > worst["drop"]):
            worst = {"ply": ply + 1, "san": san, "before": before, "after": after, "drop": round(drop, 3)}

    mine, opp = side[True], side[False]
    acc = game_accuracy([50 + 50 * wc(e) for e in evals], accs)
    my_sign = 1 if me == chess.WHITE else -1
    return gid, {
        "acc": acc[True], "oacc": acc[False],
        "b": mine["b"], "m": mine["m"], "i": mine["i"],
        "ob": opp["b"], "om": opp["m"], "oi": opp["i"],
        "bp": my_blunders, "blow": low_clock_blunders,
        "first": first_blunder,
        "end": my_sign * evals[-1],          # final eval from my side, centipawns
        "worst": worst if worst and worst["drop"] >= 0.1 else None,
        "plies": len(meta),
        "br": brilliant, "obr": opp_brilliant,
        "v": VERSION,
    }


def save(data):
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, OUT)


def main():
    start = time.time()
    try:
        with open(OUT) as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {"games": {}}
    if data.get("depth") not in (None, DEPTH):
        print(f"Depth changed from {data['depth']} to {DEPTH}; re-analyzing everything.")
        data["games"] = {}
    data.update(engine="Stockfish", depth=DEPTH)

    with open(PGNS) as f:
        todo = [json.loads(line) for line in f if line.strip()]
    # new games first, then games analyzed by an older version, newest first
    todo = [g for g in todo if data["games"].get(g["id"], {}).get("v") != VERSION]
    todo.sort(key=lambda g: (g["id"] in data["games"], -g.get("t", 0)))
    print(f"{len(data['games'])} games on file, {len(todo)} to (re)analyze, {WORKERS} workers, depth {DEPTH}.")

    done = failed = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        queue = iter(todo)
        running = set()
        for rec in queue:
            running.add(pool.submit(analyze, rec))
            if len(running) >= WORKERS * 2:
                break
        while running:
            finished, running = wait(running, return_when=FIRST_COMPLETED)
            for fut in finished:
                try:
                    gid, result = fut.result()
                    data["games"][gid] = result
                    done += 1
                except Exception as e:  # a broken PGN shouldn't stop the run
                    failed += 1
                    print("skipped a game:", e, file=sys.stderr)
            if done and done % 50 == 0:
                save(data)
            if time.time() - start < BUDGET:
                for rec in queue:
                    running.add(pool.submit(analyze, rec))
                    if len(running) >= WORKERS * 2:
                        break
    for e in _engines:
        e.quit()
    save(data)
    left = len(todo) - done - failed
    print(f"Analyzed {done} games in {time.time() - start:.0f}s ({failed} skipped, {left} left for the next run).")


if __name__ == "__main__":
    main()
