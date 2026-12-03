// Pulls every game for one chess.com player in one time control from the
// public Published-Data API and writes site/data/games.json.
// Also writes work/pgns.jsonl (not committed) for scripts/analyze.py.
// Usage: node scripts/fetch-games.mjs   (env: CHESS_USER, TIME_CONTROL)
import { writeFile, mkdir } from 'node:fs/promises';

const USER = (process.env.CHESS_USER || 'TOTYLacroix').toLowerCase();
const TIME_CONTROL = process.env.TIME_CONTROL || '300'; // 300 = 5|0
const OUT = new URL('../site/data/games.json', import.meta.url);
const PGNS = new URL('../work/pgns.jsonl', import.meta.url);
const UA = `chess-stats-site/1.0 (GitHub Actions; username: ${USER})`;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function get(url) {
  for (let attempt = 1; attempt <= 5; attempt++) {
    const res = await fetch(url, { headers: { 'User-Agent': UA, Accept: 'application/json' } });
    if (res.ok) return res.json();
    if (res.status === 429 || res.status >= 500) { await sleep(1500 * attempt); continue; }
    throw new Error(`${url} answered ${res.status}`);
  }
  throw new Error(`${url} kept failing`);
}

const END = new Set(['Defense', 'Opening', 'Gambit', 'Game', 'System', 'Attack']);
const FIX = { Queens: "Queen's", Kings: "King's", Birds: "Bird's", Owens: "Owen's", Alekhines: "Alekhine's",
  Philidors: "Philidor's", Petrovs: "Petrov's", Bishops: "Bishop's" };

// "Caro-Kann-Defense-Advance-Variation-3...Bf5" -> "Caro Kann Defense"
function openingFamily(slug) {
  if (!slug) return 'Unknown';
  const w = slug.split('...')[0].split('-');
  let out = [];
  for (let i = 0; i < w.length; i++) {
    if (/^\d/.test(w[i])) break;
    out.push(w[i]);
    if (END.has(w[i])) {
      if (w[i + 1] === 'Accepted' || w[i + 1] === 'Declined') out.push(w[i + 1]);
      break;
    }
  }
  if (out.length > 4) out = out.slice(0, 3);
  return out.map((x) => FIX[x] || x).join(' ') || 'Unknown';
}

const WIN_HOW = { resigned: 'Opponent resigned', checkmated: 'Checkmate', timeout: 'Opponent flagged', abandoned: 'Opponent abandoned' };
const LOSS_HOW = { resigned: 'Resigned', checkmated: 'Checkmated', timeout: 'Lost on time', abandoned: 'Abandoned' };
const DRAW_HOW = { repetition: 'Repetition', stalemate: 'Stalemate', insufficient: 'Insufficient material',
  timevsinsufficient: 'Timeout vs. insufficient', agreed: 'Agreed', '50move': '50-move rule' };

function toRow(g, user) {
  const white = g.white.username.toLowerCase() === user;
  const me = white ? g.white : g.black;
  const opp = white ? g.black : g.white;
  let res, how;
  if (me.result === 'win') { res = 'W'; how = WIN_HOW[opp.result] || opp.result; }
  else if (LOSS_HOW[me.result]) { res = 'L'; how = LOSS_HOW[me.result]; }
  else { res = 'D'; how = DRAW_HOW[me.result] || me.result; }
  const slug = ((g.pgn || '').match(/\[ECOUrl "[^"]*\/openings\/([^"]*)"/) || [])[1] || '';
  const acc = g.accuracies ? (white ? g.accuracies.white : g.accuracies.black) : null;
  return {
    id: String(g.url || '').split('/').pop() || g.uuid, t: g.end_time, c: white ? 'w' : 'b', r: me.rating, o: opp.rating, res, how,
    op: openingFamily(slug), opf: slug.replace(/-/g, ' '), acc: acc ?? null, rated: !!g.rated, url: g.url
  };
}

async function main() {
  const { archives } = await get(`https://api.chess.com/pub/player/${USER}/games/archives`);
  const games = [], pgns = [];
  for (const url of archives) {          // one request at a time, as chess.com asks
    const month = await get(url);
    for (const g of month.games || []) {
      if (g.rules !== 'chess' || g.time_control !== TIME_CONTROL) continue;
      const row = toRow(g, USER);
      games.push(row);
      if (g.pgn) pgns.push(JSON.stringify({ id: row.id, c: row.c, t: row.t, pgn: g.pgn }));
    }
  }
  games.sort((a, b) => a.t - b.t);
  const data = { user: USER, time_control: TIME_CONTROL, generated: new Date().toISOString(), games };
  await mkdir(new URL('.', OUT), { recursive: true });
  await writeFile(OUT, JSON.stringify(data));
  await mkdir(new URL('.', PGNS), { recursive: true });
  await writeFile(PGNS, pgns.join('\n') + '\n');
  console.log(`Wrote ${games.length} games from ${archives.length} monthly archives.`);
}

main().catch((e) => { console.error(e); process.exit(1); });
