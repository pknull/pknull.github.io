(function() {
  'use strict';

  function showToast(message, type) {
    type = type || 'info';
    var toast = document.createElement('div');
    toast.className = 'toast toast-' + type;
    toast.setAttribute('role', 'alert');
    toast.setAttribute('aria-live', 'polite');
    toast.textContent = message;
    document.body.appendChild(toast);

    requestAnimationFrame(function() {
      toast.classList.add('toast-visible');
    });

    setTimeout(function() {
      toast.classList.remove('toast-visible');
      setTimeout(function() {
        toast.remove();
      }, 300);
    }, 3000);
  }

  var MODES = ['auto', 'light', 'dark'];
  var modeToggleBtn = document.getElementById('mode-toggle');
  var prefersDarkMq = window.matchMedia('(prefers-color-scheme: dark)');
  var currentMode = getStoredMode();
  var CACHE_VERSION = (document.querySelector('meta[name="build-id"]') || {}).content || 'dev';

  function getStoredMode() {
    var value = localStorage.getItem('pk-mode');
    return MODES.indexOf(value) >= 0 ? value : 'auto';
  }

  function resolveMode(mode) {
    if (mode === 'auto') return prefersDarkMq.matches ? 'dark' : 'light';
    return mode;
  }

  function applyMode(mode) {
    var resolved = resolveMode(mode);
    if (resolved === 'dark') {
      document.documentElement.setAttribute('data-mode', 'dark');
    } else {
      document.documentElement.removeAttribute('data-mode');
    }
    if (modeToggleBtn) {
      modeToggleBtn.textContent = mode.toUpperCase();
      modeToggleBtn.setAttribute('aria-label', 'Color mode: ' + mode + '. Click to cycle.');
    }
  }

  applyMode(currentMode);

  if (modeToggleBtn) {
    modeToggleBtn.addEventListener('click', function() {
      var idx = MODES.indexOf(currentMode);
      currentMode = MODES[(idx + 1) % MODES.length];
      localStorage.setItem('pk-mode', currentMode);
      applyMode(currentMode);
    });
  }

  if (prefersDarkMq.addEventListener) {
    prefersDarkMq.addEventListener('change', function() {
      if (currentMode === 'auto') applyMode('auto');
    });
  } else if (prefersDarkMq.addListener) {
    prefersDarkMq.addListener(function() {
      if (currentMode === 'auto') applyMode('auto');
    });
  }

  var consentBanner = document.getElementById('consent-banner');
  var consentAccept = document.getElementById('consent-accept');
  var consentDecline = document.getElementById('consent-decline');
  var previousActiveElement = null;

  function showConsentBanner() {
    if (!consentBanner || !consentAccept) return;
    previousActiveElement = document.activeElement;
    consentBanner.hidden = false;
    consentBanner.setAttribute('aria-hidden', 'false');
    consentAccept.focus();
  }

  function hideConsentBanner() {
    if (!consentBanner) return;
    consentBanner.hidden = true;
    if (previousActiveElement && previousActiveElement !== document.body) {
      previousActiveElement.focus();
    }
    if (document.activeElement === document.body || consentBanner.contains(document.activeElement)) {
      var skipLink = document.querySelector('.skip-link');
      if (skipLink) skipLink.focus();
    }
    consentBanner.setAttribute('aria-hidden', 'true');
  }

  if (consentBanner && consentAccept && consentDecline) {
    consentBanner.addEventListener('keydown', function(e) {
      if (e.key === 'Tab') {
        var focusable = consentBanner.querySelectorAll('button');
        var first = focusable[0];
        var last = focusable[focusable.length - 1];

        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
      if (e.key === 'Escape') {
        localStorage.setItem('analytics_consent', 'denied');
        hideConsentBanner();
      }
    });

    if (!localStorage.getItem('analytics_consent')) showConsentBanner();

    consentAccept.onclick = function() {
      localStorage.setItem('analytics_consent', 'granted');
      if (typeof loadGoogleAnalytics === 'function') loadGoogleAnalytics();
      hideConsentBanner();
    };

    consentDecline.onclick = function() {
      localStorage.setItem('analytics_consent', 'denied');
      hideConsentBanner();
    };
  }

  // The mark and the spoken note every link off the site carries. The build
  // gives the same pair to the links it writes.
  var OUTBOUND_MARK = '\u2197\uFE0E';
  var OUTBOUND_NOTE = ' (opens elsewhere, in a new tab)';

  function textSpan(className, text) {
    var span = document.createElement('span');
    span.className = className;
    span.textContent = text;
    return span;
  }

  function isOutbound(href) {
    return typeof href === 'string' && /^https?:\/\//i.test(href);
  }

  // `noopener` only: the board uses the referrer for its own link back.
  function openElsewhere(link, markHost) {
    link.target = '_blank';
    link.rel = 'noopener';
    var mark = textSpan('out-mark', OUTBOUND_MARK);
    mark.setAttribute('aria-hidden', 'true');
    (markHost || link).appendChild(mark);
    link.appendChild(textSpan('sr-only', OUTBOUND_NOTE));
  }

  var fetchCache = {};

  function jsonSessionKey(url) { return 'pk-json:' + url + '?v=' + CACHE_VERSION; }

  function readJsonSession(url) {
    try {
      var raw = sessionStorage.getItem(jsonSessionKey(url));
      return raw ? JSON.parse(raw) : null;
    } catch (e) { return null; }
  }

  function fetchJson(url) {
    var key = url + '?v=' + CACHE_VERSION;
    if (fetchCache[key]) return Promise.resolve(fetchCache[key]);
    return fetch(key, { cache: 'no-cache' })
      .then(function(response) {
        if (!response.ok) throw new Error('server-error');
        return response.json();
      })
      .then(function(data) {
        fetchCache[key] = data;
        try { sessionStorage.setItem(jsonSessionKey(url), JSON.stringify(data)); } catch (e) {}
        return data;
      });
  }

  function daysAgo(iso) {
    var then = new Date(iso + 'T00:00:00');
    if (isNaN(then.getTime())) return null;
    var ms = Date.now() - then.getTime();
    var days = Math.floor(ms / 86400000);
    if (days <= 0) return 'today';
    if (days === 1) return 'yesterday';
    return days + 'd ago';
  }

  // Earliest verified versions of these pages, before they moved to the board.
  var BOARD_ORIGINAL_DATES = new Map([
    ['oneshots', '2026-10-19'],
    ['rpg', '2026-10-19'],
    ['hush-map', '2026-09-24'],
    ['hush-flowchart', '2026-09-08'],
    ['hush-timeline', '2026-09-08'],
    ['maze', '2026-07-13'],
    ['resume', '2026-04-30']
  ]);

  function boardList(entries) {
    var list = document.createElement('ol');
    list.className = 'post-list tight board-list';
    entries.forEach(function(entry) {
      var pin = entry.pin;
      var row = document.createElement('li');
      var link = document.createElement('a');
      link.href = pin.url;
      link.title = typeof pin.description === 'string' ? pin.description : '';
      if (entry.date) {
        var date = document.createElement('time');
        date.className = 'pl-date';
        date.setAttribute('datetime', entry.date);
        date.textContent = entry.date.replace(/-/g, '.');
        if (!entry.published) date.title = 'Earliest verified version';
        link.appendChild(date);
      }
      link.appendChild(textSpan('pl-title', entry.title));
      // A page anyone can open carries the outbound mark alone.
      var tag = textSpan('pl-tag', pin.access === 'public' ? ''
        : pin.access === 'code' ? 'code needed'
        : pin.access === 'people' ? 'sign-in needed' : 'private');
      link.appendChild(tag);
      openElsewhere(link, tag);
      row.appendChild(link);
      list.appendChild(row);
    });
    return list;
  }

  function initBoard() {
    var section = document.querySelector('main[data-page-kind="home"] section[data-board]');
    if (!section) return;
    var board = section.getAttribute('data-board');
    var content = section.querySelector('[data-board-list]');
    if (!board || !content) return;

    // The board accepts a plain cross-origin request, without a preflight.
    fetch(board + '/_host/pins.json')
      .then(function(response) {
        if (response.status !== 200) throw new Error('board-unavailable');
        return response.json();
      })
      .then(function(data) {
        if (!data || !Array.isArray(data.pins)) throw new Error('invalid-board-list');
        var entries = [];
        data.pins.forEach(function(pin) {
          if (!pin || typeof pin.url !== 'string' || pin.url.indexOf(board + '/') !== 0) return;
          var published = typeof pin.published === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(pin.published)
            ? pin.published : '';
          var title = typeof pin.title === 'string' ? pin.title : '';
          var date = published || BOARD_ORIGINAL_DATES.get(pin.name) || '';
          entries.push({ pin: pin, published: published, date: date, title: title });
        });
        // Keep the feed's order for equal dates, and alphabetize the undated tail.
        entries.sort(function(a, b) {
          return b.date.localeCompare(a.date) || (a.date ? 0 : a.title.localeCompare(b.title));
        });
        // Today on the visitor's calendar; a post dated later is not yet an entry.
        var now = new Date(Date.now());
        var today = [now.getFullYear(), now.getMonth() + 1, now.getDate()]
          .map(function(part) { return (part < 10 ? '0' : '') + part; }).join('-');
        var latest = entries.find(function(entry) { return entry.published && entry.published <= today; });
        var age = latest ? daysAgo(latest.published) : null;
        if (entries.length) content.replaceChildren(boardList(entries));
        else content.replaceChildren();
        var lastEntry = document.getElementById('hero-last-entry');
        if (lastEntry) lastEntry.textContent = age ? ' · LAST ENTRY ' + age.toUpperCase() : '';
      })
      .catch(function() {
        // Keep the static explanation when the board cannot supply its list.
      });
  }

  function projectRow(repo) {
    if (!repo || typeof repo.name !== 'string' || !/^[A-Za-z0-9_.-]+$/.test(repo.name) || /^\.+$/.test(repo.name) ||
        (repo.visibility !== 'public' && repo.visibility !== 'private')) return null;
    var isPublic = repo.visibility === 'public';
    var address = isPublic && typeof repo.url === 'string' && /^https:\/\/github\.com\/[A-Za-z0-9-]+\/([A-Za-z0-9_.-]+)$/.exec(repo.url);
    if (isPublic && (!address || address[1] !== repo.name)) return null;

    var item = document.createElement('li');
    item.className = isPublic ? 'repo-public' : 'repo-private';
    var row = document.createElement(isPublic ? 'a' : 'div');
    row.className = 'repo-row';
    if (isPublic) row.href = repo.url;
    var date = typeof repo.pushed === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(repo.pushed) ? repo.pushed.replace(/-/g, '.') : '';
    row.appendChild(textSpan('pl-date', date));

    var title = textSpan('pl-title', '');
    title.appendChild(textSpan('repo-name', repo.name));
    if (typeof repo.description === 'string' && repo.description) {
      var description = textSpan('repo-desc', repo.description);
      description.title = repo.description;
      title.append(' ', description);
    }
    row.appendChild(title);

    var tags = textSpan('pl-tag', '');
    if (typeof repo.language === 'string' && repo.language) tags.appendChild(textSpan('repo-lang', repo.language));
    if (repo.fork === true) tags.append(' ', textSpan('repo-mark', 'fork'));
    if (repo.archived === true) tags.append(' ', textSpan('repo-mark', 'archived'));
    if (!isPublic) tags.append(' ', textSpan('repo-private-word', 'private'));
    row.appendChild(tags);
    if (isPublic) openElsewhere(row);
    item.appendChild(row);
    return item;
  }

  function initProjects() {
    var section = document.getElementById('projects');
    var feed = section && section.getAttribute('data-projects-feed');
    var content = section && section.querySelector('[data-projects-list]');
    if (!feed || !content) return;

    fetch(feed, { cache: 'no-cache', credentials: 'omit' })
      .then(function(response) {
        if (!response.ok) throw new Error('projects-unavailable');
        return response.json();
      })
      .then(function(data) {
        if (!data || !Array.isArray(data.repos) || !data.repos.length || content.contains(document.activeElement)) return;
        var list = document.createElement('ol');
        list.className = 'post-list tight repo-list';
        var rows = data.repos.map(projectRow);
        if (rows.some(function(row) { return !row; })) return;
        rows.forEach(function(row) { list.appendChild(row); });
        content.replaceChildren(list);
      })
      .catch(function() {
        // Keep the built list when the live feed cannot be read.
      });
  }

  var WMO_LABELS = {
    0: 'clear', 1: 'clear', 2: 'partly cloudy', 3: 'overcast',
    45: 'fog', 48: 'fog',
    51: 'drizzle', 53: 'drizzle', 55: 'drizzle',
    56: 'freezing drizzle', 57: 'freezing drizzle',
    61: 'rain', 63: 'rain', 65: 'rain',
    66: 'freezing rain', 67: 'freezing rain',
    71: 'snow', 73: 'snow', 75: 'snow', 77: 'snow',
    80: 'showers', 81: 'showers', 82: 'showers',
    85: 'snow showers', 86: 'snow showers',
    95: 'thunder', 96: 'thunder', 99: 'thunder'
  };

  var WEATHER_CACHE_KEY = 'pk-weather-cache-v2';
  var WEATHER_LOCATION_KEY = 'pk-weather-location-v1';
  var WEATHER_CACHE_TTL = 30 * 60 * 1000;

  function weatherLocationKey(coords) {
    if (!coords || coords.length !== 2) return '';
    return String(coords[0]) + ',' + String(coords[1]);
  }

  function validWeatherCoords(coords) {
    return coords && coords.length === 2 &&
      typeof coords[0] === 'number' && isFinite(coords[0]) &&
      typeof coords[1] === 'number' && isFinite(coords[1]) &&
      coords[0] >= -90 && coords[0] <= 90 &&
      coords[1] >= -180 && coords[1] <= 180;
  }

  function roundWeatherCoords(latitude, longitude) {
    var coords = [
      Math.round(Number(latitude) * 100) / 100,
      Math.round(Number(longitude) * 100) / 100
    ];
    return validWeatherCoords(coords) ? coords : null;
  }

  function readStoredWeatherLocation() {
    try {
      var raw = localStorage.getItem(WEATHER_LOCATION_KEY);
      if (!raw) return null;
      var stored = JSON.parse(raw);
      var coords = stored && [stored.lat, stored.lon];
      return validWeatherCoords(coords) ? coords : null;
    } catch (e) {
      return null;
    }
  }

  function storeWeatherLocation(coords) {
    try {
      localStorage.setItem(WEATHER_LOCATION_KEY, JSON.stringify({
        lat: coords[0],
        lon: coords[1]
      }));
    } catch (e) {}
  }

  function fetchWeather(coords, tz) {
    if (!validWeatherCoords(coords)) return Promise.resolve(null);
    try {
      var raw = localStorage.getItem(WEATHER_CACHE_KEY);
      if (raw) {
        var cached = JSON.parse(raw);
        var fresh = cached && (Date.now() - cached.t) < WEATHER_CACHE_TTL;
        var sameLoc = cached && cached.lat === coords[0] && cached.lon === coords[1];
        if (fresh && sameLoc) return Promise.resolve(cached.v);
      }
    } catch (e) {}

    var url = 'https://api.open-meteo.com/v1/forecast' +
      '?latitude=' + encodeURIComponent(coords[0]) +
      '&longitude=' + encodeURIComponent(coords[1]) +
      '&current=temperature_2m,weather_code' +
      '&temperature_unit=celsius' +
      (tz ? '&timezone=' + encodeURIComponent(tz) : '');

    return fetch(url, { cache: 'default' })
      .then(function(response) { return response.ok ? response.json() : null; })
      .then(function(data) {
        if (!data || !data.current) return null;
        var value = {
          temp: Math.round(data.current.temperature_2m),
          code: data.current.weather_code,
          label: WMO_LABELS[data.current.weather_code] || ''
        };
        try {
          localStorage.setItem(WEATHER_CACHE_KEY, JSON.stringify({
            t: Date.now(),
            lat: coords[0],
            lon: coords[1],
            v: value
          }));
        } catch (e) {}
        return value;
      })
      .catch(function() {
        return null;
      });
  }

  function readCachedWeather(coords) {
    if (!validWeatherCoords(coords)) return null;
    try {
      var raw = localStorage.getItem(WEATHER_CACHE_KEY);
      if (!raw) return null;
      var cached = JSON.parse(raw);
      var fresh = cached && (Date.now() - cached.t) < WEATHER_CACHE_TTL;
      var sameLoc = cached && cached.lat === coords[0] && cached.lon === coords[1];
      return fresh && sameLoc ? cached.v : null;
    } catch (e) {
      return null;
    }
  }

  function afterFirstInteraction(callback) {
    var done = false;
    var events = ['pointerdown', 'keydown', 'touchstart', 'scroll'];
    function cleanup() {
      events.forEach(function(name) {
        window.removeEventListener(name, onFirstInteraction, listenerOpts);
      });
    }
    function onFirstInteraction() {
      if (done) return;
      done = true;
      cleanup();
      callback();
    }
    var listenerOpts = { once: true, passive: true };
    events.forEach(function(name) {
      window.addEventListener(name, onFirstInteraction, listenerOpts);
    });
  }

  var nowWeatherContext = null;
  var nowWeatherRequestedFor = {};

  function paintNowWeather(context, weather) {
    if (!context || !context.nowEl) return;
    var bits = [];
    if (context.loc) bits.push(context.loc);
    if (weather && typeof weather.temp === 'number') {
      bits.push(weather.temp + '°C' + (weather.label ? ' ' + weather.label : ''));
    }
    var str = bits.join(' · ');
    if (context.nowEl.textContent !== str) context.nowEl.textContent = str;
    context.nowEl.setAttribute(
      'aria-label',
      (str ? 'Current conditions: ' + str + '. ' : '') +
      'Use your current location for weather.'
    );
    context.nowEl.title = 'Use your current location for weather';
  }

  function requestNowWeather(context, reportFailure, force) {
    if (!context || !validWeatherCoords(context.coords)) return;
    var key = context.key;
    if (!force && nowWeatherRequestedFor[key]) return;
    nowWeatherRequestedFor[key] = true;
    fetchWeather(context.coords, context.tz).then(function(weather) {
      var current = nowWeatherContext;
      if (!current || current.key !== key) return;
      paintNowWeather(current, weather);
      if (!weather && reportFailure) {
        showToast('Weather unavailable; keeping the local readout.', 'error');
      }
    });
  }

  function setNowLocationBusy(nowEl, busy) {
    nowEl.disabled = busy;
    nowEl.setAttribute('aria-busy', busy ? 'true' : 'false');
    if (busy) {
      nowEl.textContent = 'LOCATING…';
      nowEl.setAttribute('aria-label', 'Finding your current location.');
    }
  }

  function bindNowLocationControl(nowEl) {
    if (!nowEl || nowEl.dataset.locationBound === 'true') return;
    nowEl.dataset.locationBound = 'true';
    nowEl.addEventListener('click', function() {
      if (!navigator.geolocation) {
        showToast('Location is unavailable in this browser; showing Eugene.', 'error');
        return;
      }

      setNowLocationBusy(nowEl, true);
      navigator.geolocation.getCurrentPosition(function(position) {
        var coords = roundWeatherCoords(
          position.coords.latitude,
          position.coords.longitude
        );
        setNowLocationBusy(nowEl, false);
        if (!coords) {
          if (nowWeatherContext) {
            paintNowWeather(nowWeatherContext, readCachedWeather(nowWeatherContext.coords));
          }
          showToast('Location returned invalid coordinates; keeping the existing readout.', 'error');
          return;
        }

        storeWeatherLocation(coords);
        nowWeatherContext = {
          nowEl: nowEl,
          coords: coords,
          tz: 'auto',
          loc: 'LOCAL',
          key: weatherLocationKey(coords)
        };
        paintNowWeather(nowWeatherContext, readCachedWeather(coords));
        requestNowWeather(nowWeatherContext, true, true);
      }, function() {
        setNowLocationBusy(nowEl, false);
        var current = nowWeatherContext;
        if (current) paintNowWeather(current, readCachedWeather(current.coords));
        var retained = current && current.loc === 'LOCAL' ? 'the saved location' : 'Eugene';
        showToast('Location unavailable; keeping ' + retained + '.', 'error');
      }, {
        enableHighAccuracy: false,
        timeout: 8000,
        maximumAge: 6 * 60 * 60 * 1000
      });
    });
  }

  // One status entry: a link out when the data names an address elsewhere,
  // plain words otherwise, so an old record cannot point at a page that is gone.
  function paintNowItem(element, words, href) {
    var outbound = isOutbound(href);
    var signature = words.textContent + '|' + (outbound ? href : '');
    if (element.dataset.sig === signature) return;
    element.innerHTML = '';
    if (outbound) {
      var link = document.createElement('a');
      link.href = href;
      link.appendChild(words);
      openElsewhere(link);
      element.appendChild(link);
    } else {
      element.appendChild(words);
    }
    element.dataset.sig = signature;
  }

  function renderNowStrip(meta, reading, gaming, coding) {
    var nowEl = document.getElementById('now-val-now');
    var readingEl = document.getElementById('now-val-reading');
    var gamingEl = document.getElementById('now-val-gaming');
    var buildingEl = document.getElementById('now-val-building');
    if (!nowEl && !readingEl && !gamingEl && !buildingEl) return;

    {
      meta = meta || {};
      var now = meta.now || {};

      if (readingEl) {
        var title = (reading && reading.title) || now.reading || '';
        if (title) {
          var book = document.createElement('em');
          book.className = 'now-text';
          book.textContent = title;
          paintNowItem(readingEl, book, reading && reading.url);
        }
      }

      if (gamingEl) {
        var gamingLabel = (gaming && gaming.label) || (now.gaming && now.gaming.label) || '';
        if (gamingLabel) {
          paintNowItem(gamingEl, textSpan('now-text', gamingLabel),
            (gaming && gaming.href) || (now.gaming && now.gaming.href));
        }
      }

      if (buildingEl) {
        var buildingLabel = (coding && coding.label) || (now.building && now.building.label) || '';
        if (buildingLabel) {
          paintNowItem(buildingEl, textSpan('now-text', buildingLabel),
            (coding && coding.href) || (now.building && now.building.href));
        }
      }

      if (!nowEl) return;
      var storedCoords = readStoredWeatherLocation();
      var coords = storedCoords || now.coords;
      nowWeatherContext = {
        nowEl: nowEl,
        coords: coords,
        tz: storedCoords ? 'auto' : now.timezone,
        loc: storedCoords ? 'LOCAL' : (now.location || ''),
        key: weatherLocationKey(coords)
      };
      bindNowLocationControl(nowEl);

      var cachedWeather = readCachedWeather(coords);
      paintNowWeather(nowWeatherContext, cachedWeather);
      if (!cachedWeather && validWeatherCoords(coords) && !nowWeatherRequestedFor[nowWeatherContext.key]) {
        var initialKey = nowWeatherContext.key;
        afterFirstInteraction(function() {
          var current = nowWeatherContext;
          if (current && current.key === initialKey) requestNowWeather(current, false, false);
        });
      }
    }
  }

  // Paint instantly from the session cache (no `…` flash, no refetch on nav).
  function seedNowStrip() {
    var meta = readJsonSession('/meta.json');
    if (!meta) return;
    renderNowStrip(
      meta,
      readJsonSession('/reading.json'),
      readJsonSession('/gaming.json'),
      readJsonSession('/coding.json')
    );
  }

  // Refresh from network, persist to session, repaint silently (idempotent).
  function initNowStrip() {
    var nowEl = document.getElementById('now-val-now');
    var readingEl = document.getElementById('now-val-reading');
    var gamingEl = document.getElementById('now-val-gaming');
    var buildingEl = document.getElementById('now-val-building');
    if (!nowEl && !readingEl && !gamingEl && !buildingEl) return;

    Promise.all([
      fetchJson('/meta.json').catch(function() { return {}; }),
      fetchJson('/reading.json').catch(function() { return null; }),
      fetchJson('/gaming.json').catch(function() { return null; }),
      fetchJson('/coding.json').catch(function() { return null; })
    ]).then(function(arr) {
      renderNowStrip(arr[0], arr[1], arr[2], arr[3]);
    });
  }

  function readRotationItems(element, attribute) {
    if (!element) return [];
    try {
      var items = JSON.parse(element.getAttribute(attribute) || '[]');
      return Array.isArray(items) ? items.filter(function(item) {
        return typeof item === 'string' && item;
      }) : [];
    } catch (e) {
      return [];
    }
  }

  var SCRAMBLE_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
  var SCRAMBLE_TRIES = 8;

  function randomScrambleCharacter(model) {
    if (!/[A-Za-z]/.test(model || '')) return model || '';
    var character = SCRAMBLE_ALPHABET[Math.floor(Math.random() * SCRAMBLE_ALPHABET.length)];
    return model === model.toLowerCase() ? character.toLowerCase() : character;
  }

  function scrambleValue(previousText, nextText, reducedMotion, render, onComplete) {
    var length = Math.max(previousText.length, nextText.length);
    var sharedLength = 0;
    var frame = 0;
    while (sharedLength < previousText.length && sharedLength < nextText.length &&
           previousText[sharedLength] === nextText[sharedLength]) {
      sharedLength += 1;
    }

    function renderFrame() {
      if (reducedMotion.matches) {
        render(nextText);
        onComplete();
        return;
      }
      var output = '';
      var settled = true;

      for (var index = 0; index < length; index += 1) {
        var nextCharacter = nextText[index] || '';
        var previousCharacter = previousText[index] || '';
        var attempts = frame - (index - sharedLength);

        if (index < sharedLength) {
          output += nextCharacter;
          continue;
        }

        if (!nextCharacter) {
          if (attempts < 0) {
            output += previousCharacter;
            settled = false;
          } else if (attempts < SCRAMBLE_TRIES) {
            output += randomScrambleCharacter(previousCharacter);
            settled = false;
          }
          continue;
        }

        if (attempts >= SCRAMBLE_TRIES) {
          output += nextCharacter;
        } else if (attempts < 0) {
          output += previousCharacter;
          settled = false;
        } else {
          output += randomScrambleCharacter(nextCharacter);
          settled = false;
        }
      }

      render(output);
      if (settled) {
        onComplete();
        return;
      }
      frame += 1;
      window.setTimeout(renderFrame, 45);
    }

    renderFrame();
  }

  function initHeroRotations() {
    var descriptorEl = document.getElementById('hero-descriptor');
    var mainEl = document.getElementById('main');
    var descriptors = readRotationItems(descriptorEl, 'data-descriptors');
    var edgeLabels = readRotationItems(mainEl, 'data-edge-labels');
    if (descriptors.length < 2 && edgeLabels.length < 2) return;
    var reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

    var descriptorIndex = 0;
    var edgeIndex = 0;
    var changing = false;
    window.setInterval(function() {
      if (reducedMotion.matches || document.hidden || changing) return;
      changing = true;
      var descriptorWillChange = descriptors.length > 1 && descriptorEl;
      var edgeWillChange = edgeLabels.length > 1 && mainEl;
      var pendingChanges = (descriptorWillChange ? 1 : 0) + (edgeWillChange ? 1 : 0);
      function finishChange() {
        pendingChanges -= 1;
        if (pendingChanges === 0) changing = false;
      }

      if (descriptorWillChange) {
        descriptorIndex = (descriptorIndex + 1) % descriptors.length;
        scrambleValue(
          descriptorEl.textContent,
          descriptors[descriptorIndex],
          reducedMotion,
          function(value) { descriptorEl.textContent = value; },
          finishChange
        );
      }
      if (edgeWillChange) {
        edgeIndex = (edgeIndex + 1) % edgeLabels.length;
        scrambleValue(
          mainEl.getAttribute('data-edge-label') || '',
          edgeLabels[edgeIndex],
          reducedMotion,
          function(value) { mainEl.setAttribute('data-edge-label', value); },
          finishChange
        );
      }
      if (pendingChanges === 0) changing = false;
    }, 5000);
  }

  seedNowStrip();

  document.addEventListener('DOMContentLoaded', function() {
    initNowStrip();
    initHeroRotations();
    initBoard();
    initProjects();
  });
})();
