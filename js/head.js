// Runs in <head> before the page paints. Kept out of the page itself because
// the site's Content-Security-Policy allows no inline script.

// Color mode: set before first paint so a dark page never flashes light.
(function(){
  try {
    var stored = localStorage.getItem('pk-mode');
    var mode = stored === 'dark' || stored === 'light' || stored === 'auto' ? stored : 'auto';
    var resolved = mode === 'auto'
      ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
      : mode;
    if (resolved === 'dark') document.documentElement.setAttribute('data-mode', 'dark');
  } catch (e) {}
})();

// Analytics, loaded only after consent. js/app.js calls loadGoogleAnalytics()
// when the visitor accepts.
window.dataLayer = window.dataLayer || [];
function gtag(){dataLayer.push(arguments);}
var gaLoaded = false;

function loadGoogleAnalytics() {
  if (gaLoaded) return;
  gaLoaded = true;

  var script = document.createElement('script');
  script.async = true;
  script.src = 'https://www.googletagmanager.com/gtag/js?id=G-YBVLPYGBNY';
  document.head.appendChild(script);

  gtag('consent', 'default', {
    'ad_storage': 'denied',
    'ad_user_data': 'denied',
    'ad_personalization': 'denied',
    'analytics_storage': 'granted'
  });
  gtag('js', new Date());
  gtag('config', 'G-YBVLPYGBNY');
}

if (localStorage.getItem('analytics_consent') === 'granted') {
  loadGoogleAnalytics();
}
