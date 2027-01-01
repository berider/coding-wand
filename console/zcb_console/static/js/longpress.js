



const PRESS_MS = 500;
const PRESS_PX = 10;





export function createLongPress(act) {
  let press = null;
  let long = false;
  let timer = null;

  function end() {
    clearTimeout(timer);
    press = null;
  }

  function now(what) {
    end();
    if (long) return;
    long = true;
    act(what);
  }

  return {
    down: function (what, x, y) {
      end();
      press = { x: x, y: y };
      timer = setTimeout(function () { now(what); }, PRESS_MS);
    },
    move: function (x, y) {
      if (press && Math.hypot(x - press.x, y - press.y) > PRESS_PX) end();
    },
    end: end,
    now: now,
    fresh: function () {
      end();
      long = false;
    },
    wasLong: function () { return long; },
  };
}


export function wireLongPress(root, selector, act) {
  const press = createLongPress(act);
  const rowOf = function (event) { return event.target.closest ? event.target.closest(selector) : null; };
  document.addEventListener('pointerdown', press.fresh, true);
  root.addEventListener('pointerdown', function (event) {
    const row = rowOf(event);

    if (row && event.isPrimary !== false && event.pointerType !== 'mouse') press.down(row, event.clientX, event.clientY);
  });
  root.addEventListener('pointermove', function (event) { press.move(event.clientX, event.clientY); });
  root.addEventListener('pointerup', press.end);
  root.addEventListener('pointercancel', press.end);
  root.addEventListener('contextmenu', function (event) {
    const row = rowOf(event);
    if (!row) return;
    event.preventDefault();

    if (event.pointerType === 'touch') press.now(row);
    else act(row);
  });


  document.addEventListener('click', function (event) {
    if (!event.detail || !press.wasLong()) return;
    event.preventDefault();
    event.stopPropagation();
  }, true);
}
