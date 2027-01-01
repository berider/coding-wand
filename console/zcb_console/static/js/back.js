









export const GUARD = 'zcbBack';


export function topLayer(layers) {
  for (let i = 0; i < layers.length; i++) {
    if (layers[i].isOpen()) return layers[i];
  }
  return null;
}


export function initBack(layers) {
  let mark = 0;




  let leaving = false;

  function here() {
    return mark !== 0 && !!history.state && history.state[GUARD] === mark;
  }

  function leave() {
    leaving = true;
    history.back();
  }

  function sync() {
    if (leaving) return;
    const open = topLayer(layers) !== null;
    if (open && !here()) {

      mark = Date.now() + Math.random();
      const state = {};
      state[GUARD] = mark;
      history.pushState(state, '');
    } else if (!open && mark !== 0) {

      const ours = here();
      mark = 0;
      if (ours) leave();
    }
  }

  window.addEventListener('popstate', function () {
    if (leaving) {

      leaving = false;
    } else if (mark !== 0 && !here()) {

      mark = 0;
      const layer = topLayer(layers);
      if (layer) layer.close();
    }
    sync();
  });



  if (history.state && history.state[GUARD]) {
    if (topLayer(layers) !== null) mark = history.state[GUARD];
    else leave();
  }
  sync();

  return { sync: sync };
}
