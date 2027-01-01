




export function botIsAway(data) {
  const bot = data && typeof data === 'object' && data.bot && typeof data.bot === 'object' ? data.bot : data;
  return !!bot && bot.connected === false;
}



export function storedAwayId(answer) {
  return answer && answer.bot_away === true && typeof answer.id === 'number' ? answer.id : null;
}
