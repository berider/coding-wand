


import { $, show, make } from './ui.js';
import { T } from './texts.js';
import { codeDigits } from './buttons.js';
import { isAbsolute } from './files.js';



export function initDialogs(layers, deps) {
  const el = {
    ask: $('ask-layer'),
    askText: $('ask-text'),
    askDetail: $('ask-detail'),
    askYes: $('ask-yes'),
    askNo: $('ask-no'),
  };
  let answer = null;

  el.askYes.addEventListener('click', function () {
    const done = answer;
    answer = null;
    layers.close(el.ask);
    if (done) done(true);
  });
  el.askNo.addEventListener('click', function () { layers.close(el.ask); });



  const field = {
    layer: $('prompt-layer'),
    form: $('prompt-form'),
    title: $('prompt-title'),
    hint: $('prompt-hint'),
    input: $('prompt-input'),
    error: $('prompt-error'),
    picks: $('prompt-picks'),
    ok: $('prompt-ok'),
    cancel: $('prompt-cancel'),
  };
  let asked = null;

  function fieldError(text) {
    field.error.textContent = text || '';
    show(field.error, !!text);
  }


  function showPicks() {
    const options = asked ? asked.options : {};
    const text = field.input.value.trim();
    const list = options.picks ? options.picks(text) : [];
    field.picks.textContent = '';
    list.forEach(function (pick) {
      const item = make('li', 'pick-item');
      const button = make('button', 'pick');
      button.type = 'button';
      button.appendChild(make('span', 'pick-name', pick.name));
      button.appendChild(make('span', 'pick-folder', pick.folder));
      button.addEventListener('click', function () { take(pick.path); });
      item.appendChild(button);
      field.picks.appendChild(item);
    });

    if (!text) field.picks.style.height = '';
    const none = !list.length && !!text && !!options.picks && options.picks('').length > 0;
    if (none) field.picks.appendChild(make('li', 'no-pick', options.noPick));
    show(field.picks, list.length > 0 || none);
    return list.length > 0;
  }

  field.input.addEventListener('input', function () {
    if (!asked || !asked.options.picks) return;
    if (!field.picks.hidden && !field.picks.style.height) field.picks.style.height = field.picks.offsetHeight + 'px';
    showPicks();
  });
  field.cancel.addEventListener('click', function () { layers.close(field.layer); });
  field.form.addEventListener('submit', function (event) {
    event.preventDefault();
    const value = field.input.value.trim();
    if (!value && asked && asked.options.required) {
      field.input.focus();
      return;
    }


    const left = value && asked && asked.options.picks && !isAbsolute(value) ? asked.options.picks(value) : [];
    if (left.length > 1) field.input.blur();
    else take(left.length ? left[0].path : value);
  });


  async function take(value) {
    const mine = asked;
    if (!mine || mine.busy) return;
    mine.busy = true;
    field.ok.disabled = true;
    fieldError('');
    try {
      await mine.options.run(value);
    } catch (err) {

      mine.busy = false;
      if (asked === mine) {
        field.ok.disabled = false;
        fieldError(mine.options.errorText(err));
        field.input.focus();
      }
      return;
    }
    if (asked !== mine) return;
    asked = null;
    layers.close(field.layer);
    mine.resolve(true);
  }



  const code = {
    layer: $('code-layer'),
    form: $('code-form'),
    input: $('code-input'),
    error: $('code-error'),
    ok: $('code-ok'),
    cancel: $('code-cancel'),
  };
  let wanted = null;




  function sending(mine) {
    return !!mine && mine.busy && !!mine.send;
  }

  function codeClosed() {
    const mine = wanted;
    if (sending(mine)) {
      layers.open(code.layer, codeClosed);
      return;
    }
    wanted = null;
    if (mine) mine.resolve(false);
  }

  function codeError(text) {
    code.error.textContent = text || '';
    show(code.error, !!text);
  }

  code.cancel.addEventListener('click', function () { layers.close(code.layer); });
  code.form.addEventListener('submit', async function (event) {
    event.preventDefault();
    const mine = wanted;
    if (!mine || mine.busy) return;
    const digits = codeDigits(code.input.value);
    if (!digits) {
      code.input.focus();
      return;
    }
    mine.busy = true;
    code.ok.disabled = true;
    code.cancel.disabled = !!mine.send;
    code.ok.textContent = T.verifying;
    codeError('');
    try {
      await (mine.send || deps.verify)(digits);
    } catch (err) {
      mine.busy = false;
      if (wanted === mine) code.cancel.disabled = false;


      if (mine.send && err.status === 401) {
        if (wanted === mine) {
          wanted = null;
          layers.close(code.layer);
        }
        deps.handleError(err);
        return mine.resolve(false);
      }


      if (mine.send && err.code !== 'REVERIFY') {
        if (wanted === mine) {
          wanted = null;
          layers.close(code.layer);
        }
        return mine.reject(err);
      }

      if (err.status === 401) return deps.handleError(err);
      if (wanted === mine) {
        code.ok.disabled = false;
        code.ok.textContent = T.confirm;
        codeError(deps.errorText(err));
        code.input.value = '';
        code.input.focus();
      }
      return;
    }
    mine.busy = false;
    if (wanted !== mine) return;
    code.cancel.disabled = false;
    wanted = null;
    layers.close(code.layer);
    mine.resolve(true);
  });

  return {






    code: function (send) {


      if (sending(wanted)) return Promise.resolve(false);
      layers.close(code.layer);
      return new Promise(function (resolve, reject) {
        code.input.value = '';
        code.ok.disabled = false;
        code.cancel.disabled = false;
        code.ok.textContent = T.confirm;
        codeError('');
        wanted = { resolve: resolve, reject: reject, send: send || null, busy: false };
        layers.open(code.layer, codeClosed);
        code.input.focus();
      });
    },


    ask: function (options) {
      layers.close(el.ask);
      return new Promise(function (resolve) {
        el.askText.textContent = options.text;
        el.askDetail.textContent = options.detail || '';
        show(el.askDetail, !!options.detail);
        el.askYes.textContent = options.yes || T.ok;
        el.askYes.classList.toggle('button-danger', !!options.danger);
        el.askYes.classList.toggle('button-primary', !options.danger);
        answer = resolve;
        layers.open(el.ask, function () {
          const done = answer;
          answer = null;
          if (done) done(false);
        });
      });
    },






    line: function (options) {
      layers.close(field.layer);
      return new Promise(function (resolve) {
        field.title.textContent = options.title;
        field.hint.textContent = options.hint || '';
        show(field.hint, !!options.hint);
        field.input.value = options.value || '';
        field.input.setAttribute('placeholder', options.placeholder || '');
        if (options.maxLength) field.input.setAttribute('maxlength', String(options.maxLength));
        else field.input.removeAttribute('maxlength');
        field.ok.textContent = options.ok || T.ok;
        field.ok.disabled = false;
        fieldError('');
        asked = { options: options, resolve: resolve, busy: false };
        const listed = showPicks();
        layers.open(field.layer, function () {
          const mine = asked;
          asked = null;
          if (mine) mine.resolve(false);
        });

        if (listed && window.matchMedia('(pointer: coarse)').matches) return;
        field.input.focus();
        field.input.select();
      });
    },

    repick: function () { if (asked && asked.options.picks) showPicks(); },
  };
}
