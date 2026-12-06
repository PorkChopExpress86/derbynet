// The kiosk dashboard and the scene editor (#46). Loaded before Alpine, so
// the stores and components register on `alpine:init`.
'use strict';

// Each page keeps one sheet, which a control opens and whose hx-get loads
// its body; a body names itself when it arrives.
function kioskSheetOf(name, store) {
  return {
    open(title, ev) {
      const body = document.getElementById(`${name}-sheet-body`);
      if (body) body.innerHTML = '<p class="py-6 text-center text-ink-muted">Loading…</p>';
      Alpine.store(store).title = title;
      Alpine.store('ui').open(name, ev);
    },
    show(title) {
      Alpine.store(store).title = title;
      if (Alpine.store('ui').sheet !== name) Alpine.store('ui').open(name);
    },
  };
}

window.kioskSheet = kioskSheetOf('kiosks', 'kioskSheet');
window.sceneSheet = kioskSheetOf('scenes', 'sceneSheet');

// D126 (#369): a held Enter on a board button is one tap. Chromium clicks a
// button on each Enter keydown, auto-repeats included, so a repeat is
// cancelled before it clicks; D127 puts the focus back on the button the
// first tap's reply swapped in, where the repeats would land otherwise.
// D131 (#369): Space's auto-repeats are cancelled the same way. Chromium
// clicks a button on Space's keyup when a repeat landed on it (the PR's
// stand-in probes), so Space held on one button while the mouse clicked
// another, whose reply's swap gave the focus back to it (D127), clicked
// that one twice. A cancelled repeat arms nothing, and the button the key
// went down on still clicks on the keyup; a Space held past D125's bound
// taps nothing on release.
function ignoreKeyRepeats(board) {
  document.addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && e.repeat
        && board.contains(e.target.closest('button'))) {
      e.preventDefault();
    }
  }, true);
}

// The board's controls that D127 gives the focus back to: its buttons and
// each card's Preview link.
const BOARD_FOCUS_CONTROLS = 'button, a[href]';

// D127 (#369): after each swap of the board, a poll's, a change's reply out
// of band or a held board applied (D102, D125), the focus goes back to the
// swapped-in copy of the board control that had it, a button or a card's
// Preview link. When a rename rebuilds PHP's controls, PHP leaves the focus
// that was on Reload on the page's body (the PR's probe). "The same control"
// is the same name, value, data-action and kiosk card (D127): Reload and
// Identify share a name and value, and Page, Name, Configure and Preview
// have neither. The focus is given back only when the control that had it
// is gone and nothing else has taken the focus since, so a crew member who
// moved it elsewhere keeps it there.
function keepFocusAcrossSwaps(board) {
  let focused = null;
  document.addEventListener('focusin', (e) => {
    focused = board.contains(e.target) && e.target.matches(BOARD_FOCUS_CONTROLS)
      ? e.target : null;
  });
  // A control that lost the focus and is still in the page once that task
  // is over lost it to the crew, such as a tap on the page's background,
  // not to a swap.
  document.addEventListener('focusout', (e) => {
    const el = e.target;
    setTimeout(() => {
      if (focused === el && el.isConnected) focused = null;
    });
  });
  new MutationObserver(() => {
    if (!focused || focused.isConnected) return;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    const match = swappedInCopy(board, focused);
    focused = null;
    if (match) match.focus({ preventScroll: true });
  }).observe(board, { childList: true });
}

// "The same control" (D127): the same name, value, data-action and card, a
// kiosk's on the board (data-kiosk) or a kiosk name's in the scene editor
// (data-entry, D132).
function controlKey(el) {
  const card = el.closest('[data-kiosk], [data-entry]');
  return JSON.stringify([el.tagName, el.getAttribute('name'), el.getAttribute('value'),
    el.dataset.action, card && card.dataset.kiosk, card && card.dataset.entry]);
}

// The control under `root` that matches `gone`, which a swap removed.
function swappedInCopy(root, gone) {
  const key = controlKey(gone);
  return [...root.querySelectorAll(BOARD_FOCUS_CONTROLS)].find((el) => controlKey(el) === key);
}

// D132 (#383): a save from a sheet answers with the board, or the scene's cards,
// out of band (kiosks/views.py and scenes/views.py `changed`), which
// removes the button that opened the sheet. When the sheet closes, the
// focus goes to its swapped-in copy, matched as D127 matches. PHP's naming
// dialog gives the focus back to nothing (modal.js:63), and the reply's
// rebuild (kiosk-dashboard.js:99) leaves it on the page's body (#383's
// php-scratch probe); PHP has no page dialog, only a <select> per kiosk
// (kiosk-dashboard.js:158). The copy stands in for the opener, so it is
// focused as ui.close() focuses the opener (app.js), with no preventScroll:
// keepFocusAcrossSwaps passes it for a focus a board swap moves, which no
// key or tap of the crew's asked for.
document.addEventListener('ui:opener-gone', (e) => {
  const copy = swappedInCopy(document, e.detail.opener);
  if (copy) copy.focus();
});

document.addEventListener('alpine:init', () => {
  Alpine.store('kioskSheet', { title: '' });
  Alpine.store('sceneSheet', { title: '' });

  // The board's "Last contact: Ns ago" for a quiet kiosk, counted here each
  // second from the contact time the board carries only once the kiosk is
  // quiet, so a kiosk checking in on time never changes the board and its
  // poll answers 204. The server's clock at page load sets the offset from
  // this device's clock.
  Alpine.data('kioskDashboard', (serverNow, quiet, pollSeconds) => ({
    offset: serverNow - Date.now() / 1000,
    // How long a press holds the board's swap at most: one poll interval
    // from its pointerdown (D102, #344) or its Space keydown (D125, #369).
    pressBound: pollSeconds * 1000,
    init() {
      this.tick();
      setInterval(() => this.tick(), 1000);
      const board = document.getElementById('kiosk-board');
      derbynet.holdSwapsUnderPress('kiosk-board', () => this.pressBound);
      ignoreKeyRepeats(board);
      keepFocusAcrossSwaps(board);
    },
    tick() {
      const now = Date.now() / 1000 + this.offset;
      for (const el of document.querySelectorAll('[data-last-contact]')) {
        const age = Math.max(0, Math.floor(now - Number(el.dataset.lastContact)));
        el.hidden = age <= quiet;
        el.textContent = `Last contact: ${age}s ago`;
      }
    },
    // "New Kiosk Window", as kiosk-dashboard.js opens it.
    newWindow(url) {
      const address = `localhost ${100000 + Math.floor(Math.random() * 100000)}`;
      window.open(`${url}?address=${encodeURIComponent(address)}`, '_blank');
    },
  }));
});

// A sheet's body arrives after the sheet opens, so move the focus to its
// first field once it does.
document.addEventListener('htmx:afterSwap', (e) => {
  const id = e.detail.target && e.detail.target.id;
  if (id === 'kiosks-sheet-body' || id === 'scenes-sheet-body') {
    const first = e.detail.target.querySelector('[data-autofocus]');
    if (first) first.focus();
  }
});
