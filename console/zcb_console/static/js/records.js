





export function normalizeHistory(data) {
  const turns = [];
  (data && Array.isArray(data.turns) ? data.turns : []).forEach(function (turn) {
    if (!turn || typeof turn !== 'object') return;
    const user = typeof turn.user === 'string' ? turn.user : '';
    const answer = typeof turn.answer === 'string' ? turn.answer : '';
    if (!user.trim() && !answer.trim()) return;
    turns.push({ user: user, answer: answer, ts: typeof turn.ts === 'number' ? turn.ts : null, cut: turn.cut === true });
  });
  const before = data && typeof data.before === 'string' && data.before ? data.before : null;
  return { turns: turns, before: before };
}



export function normalizeUsage(data) {
  return {
    text: data && typeof data.text === 'string' ? data.text : '',
    at: data && typeof data.at === 'number' ? data.at : null,
    pending: !!data && data.pending === true,
  };
}



export const USAGE_AGAIN_MS = 4000;
export const USAGE_GIVE_UP_MS = 120000;


export function usageAsksAgain(usage, waitedMs) {
  return usage.pending && waitedMs < USAGE_GIVE_UP_MS;
}
