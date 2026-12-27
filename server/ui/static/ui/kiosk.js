// What every kiosk page shares (#52): the kiosk poll, the content polls,
// the event stream that runs them early, the replay handshake and the
// lost-contact banner.
//
// - The kiosk poll is `KioskPoller` of website/js/kiosk-poller.js: every 5 s
//   it asks `poll.kiosk` for this kiosk's setting, reloads when the page
//   string differs from the one loaded or a reload was asked for, and
//   otherwise hands the parameters to the page (`Kiosk.onParameters`).
//   Preview and standalone pages have no address and no kiosk poll.
// - A page registers its content poll with `Kiosk.poll(fetch, ms, mode)`
//   with the interval its PHP page polls at, cited where each page calls
//   it: `after` queues the next fetch `ms` after each reply
//   (now-racing-poller.js:33-43); `every` runs on a fixed timer.
// - The page listens to `/events` (#818), which says that something it
//   polls for changed (D21, ADR-15, #820): a `kiosk` notice runs the kiosk
//   poll, and a `race` notice the content polls, but for one registered with
//   `{notices: false}`. While the stream is open (#829), each notice-taking
//   content poll is stretched to at least 15 s (so now racing, awards, on
//   deck and results by racer poll every 15 s, please check in stays at
//   30 s, slideshow stays at 10 s, and `poll.kiosk` stays at 5 s). On a
//   poll failure, the retry is queued at the poll's own `ms`. When the
//   stream closes, errors, or hears nothing (`onopen`, `alive`, `kiosk`,
//   `race`) for 15 s, the page drops back to its own `ms` at once and
//   reopens a silent stream. `Kiosk.pollNow()` triggers the notice-taking
//   content polls.
// - `kioskNudge()` runs the kiosk poll and every content poll at once, for
//   the tests.
// - `Kiosk.paused` holds the content polls: each queues its next turn and
//   fetches nothing until it clears. Only the now-racing pages set it,
//   through a replay (kiosk-now-racing.js, D137); the other pages run
//   through a replay, as in PHP only now-racing.js:3-17 and
//   now-racing-columnar.js:5-12 read its messages (D140).
(function () {
  'use strict';

  var config = JSON.parse(document.getElementById('kiosk-config').textContent);
  var polls = [];
  var unloading = false;
  var hideFailure = 0;

  var Kiosk = {
    config: config,
    parameters: config.parameters || {},
    paused: false,
    onParameters: null,
  };
  window.Kiosk = Kiosk;

  window.addEventListener('beforeunload', function () { unloading = true; });

  function failure(status, text) {
    if (unloading) return;
    var banner = document.getElementById('ajax-failure');
    if (!banner) return;
    banner.querySelector('[data-ajax-status]').textContent =
      status + ' (' + (status === 0 ? 'likely timeout' : text) + ')';
    banner.hidden = false;
    clearTimeout(hideFailure);
    hideFailure = setTimeout(function () { banner.hidden = true; }, 10000);
  }

  function contact() {
    var banner = document.getElementById('ajax-failure');
    if (banner) banner.hidden = true;
  }

  // A request with no reply in 15 s is given up, so its poll queues the
  // next one: the watchdog of now-racing-poller.js:76-81, run every 2 s
  // from now-racing.js:369, queues a request once none has gone out for
  // 15 s.
  var GIVE_UP_MS = 15000;

  function get(url, headers) {
    var abort = new AbortController();
    var timer = setTimeout(function () { abort.abort(); }, GIVE_UP_MS);
    return fetch(url, {credentials: 'same-origin', headers: headers || {}, signal: abort.signal})
      .finally(function () { clearTimeout(timer); });
  }

  // GET action.php with `query`, resolving to the parsed reply. A failure
  // shows the lost-contact banner and rejects.
  Kiosk.action = function (query) {
    var url = config.action + '?' + new URLSearchParams(query).toString();
    return get(url, {Accept: 'application/json'})
      .then(function (response) {
        if (!response.ok) {
          failure(response.status, response.statusText);
          throw new Error('HTTP ' + response.status);
        }
        contact();
        return response.json();
      }, function (error) {
        failure(0, '');
        throw error;
      });
  };

  // GET a fragment of this server, as text; 204 resolves to null.
  Kiosk.fragment = function (url) {
    return get(url).then(function (response) {
      if (!response.ok) {
        failure(response.status, response.statusText);
        throw new Error('HTTP ' + response.status);
      }
      contact();
      return response.status === 204 ? null : response.text();
    }, function (error) {
      failure(0, '');
      throw error;
    });
  };

  function reload() {
    location.reload();
  }

  function setName(name) {
    document.querySelectorAll('[data-kiosk-name]').forEach(function (el) {
      el.textContent = name || '';
    });
  }

  // A notice asks beside the 5 s timer, so two of these can be out at once.
  // The page takes no reply that was asked for before one it took already,
  // but for its reload, which the server says in one reply alone.
  var asked = 0;
  var taken = 0;

  Kiosk.pollKiosk = function () {
    if (!config.address) return Promise.resolve();
    var turn = ++asked;
    return Kiosk.action({query: 'poll.kiosk', address: config.address}).then(function (data) {
      var setting = data['kiosk-setting'];
      if (turn < taken) {
        if (setting.reload) reload();
        return;
      }
      taken = turn;
      if (data.cease) {
        location.href = config.home;
        return;
      }
      setName(setting.name);
      if (setting.page !== config.loaded || setting.reload) {
        reload();
        return;
      }
      var parameters = {};
      try { parameters = JSON.parse(setting.parameters) || {}; } catch (e) { parameters = {}; }
      Kiosk.parameters = parameters;
      if (Kiosk.onParameters) Kiosk.onParameters(parameters);
    }).catch(function () {});
  };

  // Register a content poll. `fetch` returns a promise (or nothing). With
  // `{notices: false}` as `options`, no notice of the stream runs it, and
  // its interval is not stretched while the stream is open.
  var STRETCH_MS = 15000;
  var SILENT_MS = 15000;
  var streamOpen = false;

  Kiosk.poll = function (fetchFn, ms, mode, options) {
    var poll = {
      fetch: fetchFn, ms: ms, mode: mode || 'after', timer: 0, busy: false,
      notices: !options || options.notices !== false,
      again: false,  // a notice came while it was out
      stretched: false,
    };
    polls.push(poll);
    if (poll.mode === 'every') {
      poll.timer = setInterval(function () { run(poll); }, ms);
    }
    return poll;
  };

  function interval(poll) {
    return streamOpen && poll.notices ? Math.max(poll.ms, STRETCH_MS) : poll.ms;
  }

  function queue(poll, ms) {
    if (poll.mode !== 'after') return;
    clearTimeout(poll.timer);
    poll.stretched = ms > poll.ms;
    poll.timer = setTimeout(function () {
      poll.stretched = false;
      run(poll);
    }, ms);
  }

  function run(poll) {
    if (poll.busy) return;
    if (Kiosk.paused) {
      queue(poll, interval(poll));
      return;
    }
    if (poll.mode === 'after') {
      clearTimeout(poll.timer);
      poll.stretched = false;
    }
    poll.busy = true;
    var finish = function (ms) {
      poll.busy = false;
      if (poll.again) {
        poll.again = false;
        run(poll);
      } else {
        queue(poll, ms);
      }
    };
    Promise.resolve().then(poll.fetch).then(
      function () { finish(interval(poll)); },
      function () { finish(poll.ms); }
    );
  }

  // Fetch every poll endpoint now.
  window.kioskNudge = function () {
    Kiosk.pollKiosk();
    polls.forEach(run);
  };

  // A `race` notice. The reply of a poll that is out may have been read
  // before the change, so that poll runs once more after it, however many
  // notices came.
  function runForNotice(poll) {
    if (!poll.notices) return;
    if (poll.busy) poll.again = true;
    else run(poll);
  }

  Kiosk.pollNow = function () {
    polls.forEach(runForNotice);
  };

  function dropStream() {
    streamOpen = false;
    polls.forEach(function (poll) {
      if (poll.stretched) queue(poll, poll.ms);
    });
  }

  // The browser reconnects a stream that dropped by itself. It gives up on
  // a reply that is no event stream, such as nginx's 502 or the 204 of a
  // server that cannot stream, and the page then opens a new one after
  // REOPEN_MS and up to as long again, at random, so that ten kiosks do not
  // come back together. No banner: the polls tell whether the server answers.
  var REOPEN_MS = 5000;

  function listen() {
    if (!window.EventSource) return;
    // The last token of each topic. A new one is only different, not larger:
    // an event switch can make it smaller.
    var tokens = {};
    var stream = new EventSource(
      config.events + '?topics=' + (config.address ? 'kiosk,race' : 'race'));
    var silentTimer = 0;

    function resetSilent() {
      clearTimeout(silentTimer);
      silentTimer = setTimeout(onSilent, SILENT_MS);
    }

    function onSilent() {
      stream.close();
      dropStream();
      listen();
    }

    function on(topic, act) {
      stream.addEventListener(topic, function (e) {
        resetSilent();
        if (tokens[topic] === e.data) return;
        tokens[topic] = e.data;
        act();
      });
    }

    // The server sends every topic's token on each connection, and the first
    // ones all count as new, whatever they say: a change made while the page
    // was not connected brought no notice.
    stream.onopen = function () {
      tokens = {};
      streamOpen = true;
      resetSilent();
    };
    stream.addEventListener('alive', resetSilent);
    on('kiosk', Kiosk.pollKiosk);
    on('race', Kiosk.pollNow);
    stream.onerror = function () {
      dropStream();
      if (stream.readyState !== EventSource.CLOSED) return;
      clearTimeout(silentTimer);
      setTimeout(listen, REOPEN_MS + Math.random() * REOPEN_MS);
    };
    resetSilent();
  }

  Kiosk.start = function () {
    polls.forEach(run);
  };

  // Runs `change`, then glides each element from where it was to where it
  // is, and drops a newly shown one in: Svelte's animate:flip, as the #71
  // spike's flip() helper did with the Web Animations API.
  Kiosk.flip = function (elements, change) {
    var els = Array.prototype.slice.call(elements);
    var before = els.map(function (el) { return el.offsetParent ? el.getBoundingClientRect().top : null; });
    change();
    els.forEach(function (el, i) {
      if (!el.offsetParent) return;
      if (before[i] === null) {
        el.animate([{transform: 'translateY(-40px) scaleY(.4)', opacity: 0}, {transform: 'none', opacity: 1}],
                   {duration: 500, easing: 'ease-out'});
        return;
      }
      var dy = before[i] - el.getBoundingClientRect().top;
      if (dy) el.animate([{transform: 'translateY(' + dy + 'px)'}, {transform: 'none'}], {duration: 500, easing: 'ease-out'});
    });
  };

  // The playlist intermission (D12): while the playlist waits for the
  // operator, a racing page shows the leaders of the round that ended, and
  // goes back to its own content once the next round starts. `found` is the
  // poll's `intermission` value, null with none.
  var shownIntermission = '';
  Kiosk.intermission = function (found) {
    var box = document.querySelector('[data-leaders]');
    if (!box) return;
    var key = found ? JSON.stringify(found) : '';
    if (key === shownIntermission) return;
    shownIntermission = key;
    box.hidden = !found;
    if (!found) return;
    box.querySelector('[data-leaders-title]').textContent =
      found.ended ? found.ended + ' leaders' : 'Intermission';
    box.querySelector('[data-leaders-next]').textContent = 'Up next: ' + found.next;
    var list = box.querySelector('[data-leaders-list]');
    list.textContent = '';
    found.leaders.forEach(function (leader, i) {
      var li = document.createElement('li');
      li.dataset.place = leader.place;
      li.style.setProperty('--i', i);
      var place = document.createElement('b');
      place.textContent = leader.place;
      var car = document.createElement('span');
      car.textContent = leader.carnumber;
      var name = document.createElement('span');
      name.textContent = leader.name;
      li.append(place, car, name);
      list.appendChild(li);
    });
  };

  document.addEventListener('DOMContentLoaded', function () {
    if (config.address) setInterval(Kiosk.pollKiosk, 5000);
    listen();
  });
}());
