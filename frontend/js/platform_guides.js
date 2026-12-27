/* Platform "How to get started" guides — 2.65.0; per-step screenshots 4.6.4; walked with real logins 4.30.0.
 *
 * One shared, static dataset describing, per platform, how to go from nothing to
 * a working + connected credential in PawPoller, plus how to keep it alive
 * (cookies expire, Meta tokens last ~60 days, etc.). Surfaced two ways: a "Setup
 * guide" button on each Settings connect card (modal) and the Getting Started
 * hub page (#/getting-started). Pure content + a renderer — no network, no state.
 *
 * Schema per platform code:
 *   kind        'Analytics' | 'Analytics + posting'
 *   difficulty  'Easy' | 'Medium' | 'Involved'
 *   summary     one-line what-it-does
 *   need        [str]           prerequisites ("What you'll need")
 *   steps       [{t, b, link?, img?}] ordered walk-through (b may contain simple HTML;
 *               img = {src, alt} shows a screenshot under the step, click opens it full size)
 *   paste       str             where the credential goes in PawPoller
 *   renew       {when, how}     "Keeping it alive"
 *   notes       [str]           gotchas / good-to-know
 */
(function () {
  'use strict';

  // How to copy cookies out of a browser, one action per step, with the Firefox path beside
  // the Chrome/Edge one (FFCOOKIES, spec 059). `names` is markup for the cookie names.
  const cookieSteps = (site, names, { img }) => [
    { t: 'Open the developer tools', b: 'On the ' + site + ' page, press <b>F12</b> (on a Mac: <b>Cmd + Option + I</b>). A panel opens beside or under the page.' },
    { t: 'Chrome or Edge: open the cookie list', b: 'Click the <b>Application</b> tab (it may be behind <b>&raquo;</b>), then <b>Cookies</b> on the left, then the ' + site + ' address under it. A table of names and values appears.', img },
    { t: 'Firefox: open the cookie list', b: 'Click the <b>Storage</b> tab, then <b>Cookies</b> on the left, then the ' + site + ' address under it. A table of names and values appears.' },
    { t: 'Copy the values', b: 'Find ' + names + ' in the <b>Name</b> column. Double-click each one&rsquo;s <b>Value</b> and copy it. Treat them like a password: anyone holding them is signed in as you.' },
  ];
  const APP_FIRST = (site) => ({ t: 'Easiest: press Sign in', b: 'In the PawPoller desktop app, press <b>Sign in</b> beside ' + site + ' and sign in in the window that opens. On a server or seat, press <b>Sign in with the PawPoller app</b> and follow the code on screen. Then you can skip the rest of these steps.' });

  const GUIDES = {

    // ── Inkbunny ─────────────────────────────────────────────
    ib: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track your Inkbunny submission stats using your login.',
      need: ['An Inkbunny account', 'API access enabled on that account'],
      steps: [
        { t: 'Log into Inkbunny', b: 'Sign in at inkbunny.net.',
          link: { label: 'inkbunny.net', url: 'https://inkbunny.net' },
          img: { src: '/img/guides/ib/login.png', alt: 'Inkbunny\'s Login page: Username, Password, Login' } },
        { t: 'Enable API access', b: 'Go to <b>Account &rarr; Settings</b> and turn on <b>Allow API Access</b> (accept the API terms). The API uses your normal username + password to log in.',
          img: { src: '/img/guides/ib/api-access.png', alt: 'Account Settings, the API (External Scripting) box with Enable API Access ticked' } },
        { t: 'Allow the ratings you post', b: 'If you post mature/adult work, set your content-rating preferences so the API can see it.',
          img: { src: '/img/guides/ib/allowed-ratings.png', alt: 'The allowed ratings page with the Mature and Adult boxes ticked' } },
        { t: 'Connect in PawPoller', b: 'Enter your Inkbunny username and password in Settings.' },
      ],
      paste: 'Settings → Inkbunny → Username + Password',
      renew: { when: 'Only if you change your Inkbunny password', how: 'Re-enter the new password in Settings.' },
      notes: ['Nothing expires on a schedule — it stays connected until you change your password or revoke API access.'],
    },

    // ── FurAffinity ──────────────────────────────────────────
    fa: {
      kind: 'Analytics + posting', difficulty: 'Medium',
      summary: 'Track your FA gallery stats via your session cookies.',
      need: ['A FurAffinity account', 'Your logged-in cookies (a and b)'],
      steps: [
        APP_FIRST('FurAffinity'),
        { t: 'Log into FurAffinity', b: 'Sign in at furaffinity.net in a desktop browser.',
          link: { label: 'furaffinity.net', url: 'https://www.furaffinity.net' },
          img: { src: '/img/guides/fa/login.png', alt: 'FurAffinity\'s login form: Username, Password and the Cloudflare human check under them' } },
        ...cookieSteps('FurAffinity', 'the two cookies named <code>a</code> and <code>b</code>',
          { img: { src: '/img/guides/fa/devtools-cookies.png', alt: 'FurAffinity with DevTools open on Application → Cookies, the a and b rows named, their values blurred here' } }),
        { t: 'Connect in PawPoller', b: 'Paste the <code>a</code> and <code>b</code> values into the FurAffinity fields in Settings.' },
      ],
      paste: 'Settings → FurAffinity → Cookie a + Cookie b',
      renew: { when: 'Cookies expire when you log out or after a while — polling starts failing with an auth error', how: 'Log back into FA, grab fresh <code>a</code> and <code>b</code> cookies, and paste them again.' },
      notes: [
        'Posting works from the server as well as the desktop app, as long as the two cookies are fresh. A post that fails with "not logged in" means they expired: copy them again.',
        'Journals: FurAffinity asks for a CAPTCHA on every journal, so PawPoller can\'t post them. Posts → <b>New journal</b>: in the desktop app, <b>Open FurAffinity, filled in</b> opens FA\'s journal page with everything filled in, so you only tick the CAPTCHA and press Post. In a browser, <b>Copy for FurAffinity</b> copies the FA version to paste.',
        'An official FA API is in closed beta and will replace cookies eventually.',
      ],
    },

    // ── Weasyl ───────────────────────────────────────────────
    ws: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track your Weasyl stats with an API key (no password stored).',
      need: ['A Weasyl account'],
      steps: [
        { t: 'Open your API keys', b: 'On weasyl.com go to <b>Settings &rarr; Manage API Keys</b>.',
          link: { label: 'Weasyl API keys', url: 'https://www.weasyl.com/control/apikeys' } },
        { t: 'Create a key', b: 'Generate a new API key and copy it.' },
        { t: 'Connect in PawPoller', b: 'Paste the API key (and your Weasyl username) in Settings.' },
      ],
      paste: 'Settings → Weasyl → API key (+ username)',
      renew: { when: 'Never, unless you delete the key', how: 'Generate a new key on Weasyl and paste it in.' },
      notes: ['An API key is safer than a password — it can be revoked without changing your login.',
              'Journals: Posts → <b>New journal</b> posts a Weasyl journal with the same key, and can edit or remove it later.'],
    },

    // ── SoFurry ──────────────────────────────────────────────
    sf: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track your SoFurry stats and post there through the official API.',
      need: ['A SoFurry account', 'A Personal Access Token from Settings &rarr; Developer'],
      steps: [
        { t: 'Log into SoFurry', b: 'Sign in at sofurry.com with your e-mail address and password (or a passkey). Two-factor accounts are fine — the token never logs in.',
          link: { label: 'sofurry.com/login', url: 'https://sofurry.com/login' },
          img: { src: '/img/guides/sf/login.png', alt: 'SoFurry\'s Login panel: e-mail address, password, Login, or Use Passkey' } },
        { t: 'Create a Personal Access Token', b: 'Open <b>Settings &rarr; Developer &rarr; Personal Access Tokens</b>, name the token "PawPoller" and press <b>Create token</b>. Copy the token it shows — SoFurry only shows it once.',
          link: { label: 'sofurry.com/settings/pat-create', url: 'https://sofurry.com/settings/pat-create' },
          img: { src: '/img/guides/sf/pat-create.png', alt: 'SoFurry Settings, the Developer tab: Personal Access Tokens with Token name, Description and Create token' } },
        { t: 'Connect in PawPoller', b: 'Paste the token in the SoFurry field in Settings and Save. Your profile name is read from the token — there is no username or password field any more.' },
      ],
      paste: 'Settings → SoFurry → Personal Access Token',
      renew: { when: 'Only if you revoke the token on SoFurry', how: 'Create a new token under Settings → Developer and paste it.' },
      notes: [
        'PawPoller no longer stores a SoFurry password — the official API replaced the old website login.',
        'On the server SoFurry calls go through the CF proxy (its datacenter IP is blocked otherwise).',
      ],
    },

    // ── SquidgeWorld ─────────────────────────────────────────
    sqw: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track your SquidgeWorld (AO3-style archive) stats.',
      need: ['A SquidgeWorld account'],
      steps: [
        { t: 'Have your login ready', b: 'Your SquidgeWorld username and password.',
          link: { label: 'squidgeworld.org', url: 'https://squidgeworld.org' },
          img: { src: '/img/guides/sqw/login.png', alt: 'SquidgeWorld\'s Log in form: user name or email, password' } },
        { t: 'Connect in PawPoller', b: 'Enter them in the SquidgeWorld fields in Settings.',
          img: { src: '/img/guides/sqw/logged-in.png', alt: 'What a working login looks like on SquidgeWorld: the Successfully logged in banner over your dashboard' } },
      ],
      paste: 'Settings → SquidgeWorld → Username + Password',
      renew: { when: 'Only if you change your password', how: 'Re-enter the new password.' },
      notes: ['SquidgeWorld runs the same software as AO3, so hits/kudos/comments work the same way.'],
    },

    // ── AO3 ──────────────────────────────────────────────────
    ao3: {
      kind: 'Analytics', difficulty: 'Medium',
      summary: 'Track hits, kudos and comments on your AO3 works.',
      need: ['An AO3 account (username + password, OR a session cookie)'],
      steps: [
        { t: 'Choose how to log in', b: 'Easiest is your AO3 <b>username + password</b>. Alternatively you can paste the <code>_otwarchive_session</code> cookie.',
          img: { src: '/img/guides/ao3/login-filled.png', alt: 'AO3\'s Log in form with the username typed in' } },
        { t: 'Or log in with Remember me', b: 'If you prefer the cookie: log in to AO3 on a desktop browser with the <b>Remember me</b> box ticked.' },
        ...cookieSteps('AO3', '<code>_otwarchive_session</code>, then <code>remember_user_token</code>,',
          { img: { src: '/img/guides/ao3/devtools-cookies.png', alt: 'AO3 with DevTools open on Application → Cookies, the _otwarchive_session row visible' } }),
        { t: 'Connect in PawPoller', b: 'Enter your username + password (or the two cookies) in the AO3 fields in Settings.',
          img: { src: '/img/guides/ao3/logged-in.png', alt: 'What a working login looks like on AO3: the Successfully logged in banner over your dashboard' } },
      ],
      paste: 'Settings → AO3 → Username + Password (or the session and Remember me cookies)',
      renew: { when: 'PawPoller keeps a cookie sign-in renewed each time it checks AO3. The Remember me cookie lasts three months from when you logged in', how: 'If AO3 ever shows as signed out, log in again with Remember me ticked and copy both cookies again, or switch to username + password.' },
      notes: [
        'AO3 throttles datacenter IPs hard, so bulk <b>imports run from the desktop</b> app. Ongoing polling still runs server-side.',
      ],
    },

    // ── DeviantArt ───────────────────────────────────────────
    da: {
      kind: 'Analytics + posting', difficulty: 'Medium',
      summary: 'Track views/faves/comments on a DeviantArt gallery, and post to it.',
      need: ['A DeviantArt account', 'A DeviantArt "app" you register yourself — free, about two minutes'],
      steps: [
        { t: 'Sign in to DeviantArt', b: 'Sign in at deviantart.com in a desktop browser &mdash; the username comes first, then <b>Next</b> asks for the password. Everything below happens while signed in as the account you want tracked.',
          link: { label: 'deviantart.com', url: 'https://www.deviantart.com' },
          img: { src: '/img/guides/da/login.png', alt: 'DeviantArt\'s Log In dialog: the Username step with Next' } },
        { t: 'Register a DeviantArt app', b: 'Open <b>Applications</b> (under Developers) and press <b>Register Application</b>. Any name will do &mdash; "PawPoller" is fine. Set <b>Client type</b> to <b>Confidential</b>, accept the terms, and save.',
          link: { label: 'DeviantArt Applications', url: 'https://www.deviantart.com/developers/apps' } },
        { t: 'Copy the two codes it gives you', b: 'The app\'s page shows a <code>client_id</code> (a short number) and a <code>client_secret</code> (a long string). You will paste both into PawPoller. Treat the secret like a password.' },
        { t: 'Connect in PawPoller', b: 'In <b>Settings &rarr; DeviantArt</b>, paste the <code>client_id</code>, the <code>client_secret</code> and the DeviantArt <b>username to track</b>, then press <b>Connect</b>. Stats arrive on the next check.' },
        { t: 'Only if you want to post: allow it', b: 'Press <b>Authorise posting</b> and approve on DeviantArt. &#9888; DeviantArt approves <b>whichever account that browser is signed in to</b> &mdash; not the one you pressed the button for. With more than one account, open a private window, sign in as the right one, and press it there.' },
        { t: 'Add the return address to your app', b: 'DeviantArt only comes back to an address listed on your app, and it is the <b>address you opened PawPoller at</b> plus <code>/api/da/auth/callback</code>. Pressing <b>Authorise posting</b> prints the exact line to copy. Paste it into <b>Applications &rarr; Edit &rarr; OAuth2 Redirect URI Whitelist</b>, save there, then press the button again. Typical ones: <code>http://127.0.0.1:8420/api/da/auth/callback</code> for the desktop app, <code>https://yourmachine.your-tailnet.ts.net/api/da/auth/callback</code> over Tailscale, <code>https://pawpoller.yourdomain.com/api/da/auth/callback</code> on your own web address. Open PawPoller two ways and you need both lines &mdash; the list takes as many as you like. <b>Moved to a hosted seat or a new address?</b> Add the new line too (a seat&rsquo;s is <code>https://paw-yourseat.pawpoller.com/api/da/auth/callback</code>), then press Authorise posting again.' },
        // DACOOKIEGUIDE (spec 054): the cookie was one crammed note; one action per step, what you see after it.
        { t: 'Descriptions only: open DeviantArt as the posting account', b: 'You only need the next steps if you want PawPoller to <b>change descriptions</b> on DeviantArt. Tracking and posting work without them. In a desktop browser, open deviantart.com signed in as the <b>same account PawPoller posts as</b>. You should see your avatar in the top corner.',
          link: { label: 'deviantart.com', url: 'https://www.deviantart.com' } },
        { t: 'Descriptions only: open the developer tools', b: 'Press <b>F12</b> on the keyboard (on a Mac: <b>Cmd + Option + I</b>). A panel opens beside or under the page.' },
        { t: 'Descriptions only: go to Network and refresh', b: 'In that panel, click the <b>Network</b> tab, then refresh the page (<b>F5</b>). A list of requests fills up.' },
        { t: 'Descriptions only: click the first request', b: 'Click the first line in the list, the one named <code>www.deviantart.com</code>. Details for it open on the side.' },
        { t: 'Descriptions only: copy the Cookie value', b: 'In those details, scroll to <b>Request Headers</b> and find the line called <b>Cookie</b>. Select the <b>whole</b> value after it (it is very long, with many <code>name=value;</code> parts) and copy it. Copy all of it, not one part.' },
        { t: 'Descriptions only: paste it into PawPoller', b: 'In PawPoller, open your DeviantArt account\'s <b>🔑 Sign in</b>, paste the value into <code>da_cookie</code>, and press <b>Save</b>. Treat it like a password: anyone holding it is signed in as you.' },
        { t: 'Descriptions only: test it', b: 'Press the account\'s <b>Test</b> button. A green result means descriptions will sync. The cookie stops working when you sign out of DeviantArt in that browser, or after a few weeks. PawPoller then shows <b>DA-COOKIE-EXPIRED</b>: repeat these steps and paste the new value over the old one.' },
      ],
      paste: 'Settings → DeviantArt → client_id + client_secret + username to track',
      renew: { when: 'Posting stops working (tracking keeps going)', how: 'Press Authorise posting again. The app\'s own codes do not expire.' },
      notes: [
        'Tracking and posting use DeviantArt\'s official API, with no browser cookie. <b>Changing a description</b> is the one exception: DeviantArt only lets a signed-in browser do it, which is what the <b>Descriptions only</b> steps above set up.',
        '<b>DA-COOKIE-MISSING</b>: no <code>da_cookie</code> is saved, so a sync changed the title, tags and rating but not the description. Follow the Descriptions only steps, then sync again.',
        '<b>DA-COOKIE-EXPIRED</b>: the saved <code>da_cookie</code> no longer signs you in (you signed out, or it aged out after a few weeks). Copy a fresh one the same way and paste it over the old one.',
        'Tracking needs only the app. Posting as you needs the extra approval, which is the only way DeviantArt will issue that permission.',
        'Journals (Posts → <b>New journal</b>) need one more permission. If DeviantArt says so, press <b>Authorise posting</b> again: the new approval includes it.',
        'On a server, DA is polled through the Cloudflare proxy — data-centre addresses are blocked.',
      ],
    },

    // ── Wattpad ──────────────────────────────────────────────
    wp: {
      kind: 'Analytics', difficulty: 'Easy',
      summary: 'Track reads/votes/comments on a Wattpad profile — no login.',
      need: ['A Wattpad username (public data only)'],
      steps: [
        { t: 'Find the username', b: 'The @handle of the Wattpad profile you want to track.',
          link: { label: 'wattpad.com', url: 'https://www.wattpad.com' } },
        { t: 'Connect in PawPoller', b: 'Enter the Wattpad username in Settings. No password needed — it reads public stats.' },
      ],
      paste: 'Settings → Wattpad → Target user',
      renew: { when: 'Never', how: 'Nothing to renew — it uses public data.' },
      notes: ['Because it\'s public data, there\'s no login and nothing to expire.'],
    },

    // ── Itaku ────────────────────────────────────────────────
    ik: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track an Itaku gallery; add an auth token to post to it.',
      need: ['An Itaku username (for tracking)', 'An auth token (only for posting) — from your logged-in session'],
      steps: [
        { t: 'Find the username', b: 'The Itaku account to track. Tracking needs nothing else — you can stop here.',
          link: { label: 'itaku.ee', url: 'https://itaku.ee' } },
        { t: 'Grab your auth token — only if you want to POST', b: 'It is an API token, NOT a cookie (so it is not in the Cookies list). Log in at itaku.ee (<b>Log In</b>, top right), press <b>F12</b> &rarr; <b>Application</b> (Chrome/Edge) or <b>Storage</b> (Firefox) &rarr; <b>Local Storage</b> &rarr; <code>https://itaku.ee</code> and copy the value of the key named <code>token</code>. The same value also travels on every request as <code>Authorization: Token …</code> in the Network tab, if you prefer to read it there.',
          img: { src: '/img/guides/ik/devtools-local-storage.png', alt: 'Itaku with DevTools open on Application → Local Storage → itaku.ee, the token key selected' } },
        { t: 'Connect in PawPoller', b: 'Enter the username in Settings → Itaku. To also post, paste the token in the Auth token box and Save — the panel will then show "posting enabled".' },
      ],
      paste: 'Settings → Itaku → username (+ Auth token to post)',
      renew: { when: 'If posting fails with "auth token not configured" or stops working', how: 'Grab a fresh token the same way (Network tab → the value after "Authorization: Token ") and Save it again.' },
      notes: [
        'Tracking works with just the username. The auth token is needed ONLY to post (and for full-res / private imports).',
        'The token is NOT a browser cookie — it is the value after "Token " in the Authorization request header, or the token in Local Storage.',
      ],
    },

    // ── Bluesky ──────────────────────────────────────────────
    bsky: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track likes/reposts/replies and post to Bluesky.',
      need: ['A Bluesky account', 'An app password (not your main password)'],
      steps: [
        { t: 'Open App Passwords', b: 'In the Bluesky app or web: <b>Settings &rarr; Privacy and Security &rarr; App Passwords</b>.',
          link: { label: 'Bluesky app passwords', url: 'https://bsky.app/settings/app-passwords' },
          img: { src: '/img/guides/bsky/app-passwords.png', alt: 'Bluesky\'s App Passwords page with the Add App Password button and the existing passwords listed' } },
        { t: 'Create one', b: 'Press <b>Add App Password</b>, name it "PawPoller" and press <b>Next</b>. Leave direct-message access unticked — PawPoller never reads your messages.',
          img: { src: '/img/guides/bsky/add-app-password.png', alt: 'The Add App Password dialog with the name PawPoller typed in and the direct-messages box unticked' } },
        { t: 'Copy it straight away', b: 'Bluesky shows the password once (it looks like <code>xxxx-xxxx-xxxx-xxxx</code>). Copy it before pressing <b>Done</b> — after that it can only be deleted and made again.',
          img: { src: '/img/guides/bsky/app-password-created.png', alt: 'Here is your app password: the one-time password (blurred here) with a copy button and Done' } },
        { t: 'Connect in PawPoller', b: 'Enter your handle (e.g. <code>you.bsky.social</code>) and the app password in Settings.' },
      ],
      paste: 'Settings → Bluesky → Handle + App password',
      renew: { when: 'App passwords don\'t expire — only if you revoke one', how: 'Create a new app password and paste it in.' },
      notes: [
        'Always use an <b>app password</b>, never your real password — you can revoke it anytime.',
        'Posting works from any IP. Images are auto-downscaled to fit Bluesky\'s blob limit.',
      ],
    },

    // ── X / Twitter ──────────────────────────────────────────
    tw: {
      kind: 'Analytics + posting', difficulty: 'Involved',
      summary: 'Track views/likes/replies and post to X — via your session cookies.',
      need: ['An X account', 'Two logged-in cookies: auth_token and ct0'],
      steps: [
        APP_FIRST('X'),
        { t: 'Log into X', b: 'Sign in at x.com in a desktop browser.',
          link: { label: 'x.com', url: 'https://x.com' },
          img: { src: '/img/guides/tw/sign-in.png', alt: 'X\'s sign-in dialog: phone, Google or Apple, or e-mail / username then Continue' } },
        ...cookieSteps('X', 'the cookies named <code>auth_token</code> and <code>ct0</code>',
          { img: { src: '/img/guides/tw/devtools-cookies.png', alt: 'X with DevTools open on Application → Cookies, the auth_token and ct0 rows named, their values blurred here' } }),
        { t: 'Connect in PawPoller', b: 'Paste both cookies and the X username to track in Settings.' },
      ],
      paste: 'Settings → X/Twitter → auth_token + ct0 (+ target user)',
      renew: { when: 'X expires these cookies aggressively — expect to re-do this fairly often', how: 'Log into X again, grab fresh <code>auth_token</code> and <code>ct0</code> cookies, and paste them.' },
      notes: [
        'X actively fights automation, so this is the most fragile platform — posting can break when X rotates its internal endpoints.',
        'Posting reuses the same cookie session (no separate developer app needed).',
      ],
    },

    // ── Mastodon ─────────────────────────────────────────────
    mast: {
      kind: 'Analytics + posting', difficulty: 'Medium',
      summary: 'Track favourites/boosts/replies and post to Mastodon.',
      need: ['A Mastodon account on any instance', 'An access token with read + write scopes'],
      steps: [
        { t: 'Open your instance\'s Development page', b: 'On your instance go to <b>Preferences &rarr; Development &rarr; New application</b>.',
          img: { src: '/img/guides/mast/development.png', alt: 'Preferences, the Development page: Your applications with the New application button' } },
        { t: 'Create an application', b: 'Name it "PawPoller" and leave the redirect URI as it is.',
          img: { src: '/img/guides/mast/new-application.png', alt: 'The New application form: Application name, Application website, Redirect URI' } },
        { t: 'Tick the scopes', b: 'Tick the <b>read</b> scope (for polling) and <b>write</b> scope (for posting), then Submit.',
          img: { src: '/img/guides/mast/scopes.png', alt: 'The Scopes list with the top-level read and write boxes ticked' } },
        { t: 'Copy the access token', b: 'Open the app you just created and copy <b>Your access token</b>.',
          img: { src: '/img/guides/mast/application-tokens.png', alt: 'The application page: Client key, Client secret and Your access token (all three blurred here)' } },
        { t: 'Connect in PawPoller', b: 'Enter your instance URL (e.g. <code>https://mastodon.social</code>) and the access token in Settings.' },
      ],
      paste: 'Settings → Mastodon → Instance URL + Access token',
      renew: { when: 'Tokens don\'t expire unless you delete the app', how: 'Re-create the application and paste the new token.' },
      notes: [
        'For <b>posting</b> the token must include the <b>write</b> scope — a read-only token polls fine but can\'t post.',
      ],
    },

    // ── Tumblr ───────────────────────────────────────────────
    tum: {
      kind: 'Analytics + posting', difficulty: 'Medium',
      summary: 'Post your art, GIFs and video to Tumblr, and track each post\'s notes.',
      need: ['A Tumblr blog you own', 'A free Tumblr app (made in step 1 — about 5 minutes)', 'A computer, not a phone, for the app steps'],
      steps: [
        { t: 'Register a Tumblr app', b: 'Open the Tumblr apps page (logged in as the blog\'s owner) and press <b>Register application</b>.',
          link: { label: 'Tumblr OAuth apps', url: 'https://www.tumblr.com/oauth/apps' },
          img: { src: '/img/guides/tum/oauth-apps.png', alt: 'Tumblr\'s Applications page with the Register application button' } },
        { t: 'Fill in the form', b: 'Give the app any name and description, your blog\'s address as the website, and <code>https://pawpoller.com</code> as the default callback URL. Leave <b>OAuth2 redirect URLs</b> for now (step 7 fills it), tick the box, and press <b>Register</b>.',
          img: { src: '/img/guides/tum/register-app.png', alt: 'Register your application: name, website, description, contact e-mail (blurred here), callback URL' } },
        { t: 'Copy the key and the secret', b: 'Your new app shows an <b>OAuth Consumer Key</b> and, under <b>Show secret key</b>, an <b>OAuth Consumer Secret</b>. Copy both.' },
        { t: 'Add Tumblr in PawPoller', b: 'Go to <b>Settings → Platforms → Tumblr</b>. Type your blog\'s name (for example <code>myblog</code>) and paste the <b>OAuth Consumer Key</b>. Press <b>Connect</b>. You\'ll see <b>Connected — tracking</b> and your blog: PawPoller now tracks your notes.' },
        { t: 'Paste the secret and press Connect for posting', b: 'In the same card, under <b>Posting to Tumblr</b>, paste the <b>OAuth Consumer Secret</b> and press <b>Connect for posting</b>. PawPoller shows a <b>return address</b> ending in <code>/api/tum/auth/callback</code>, and a Tumblr tab opens.' },
        { t: 'If Tumblr says the address isn\'t allowed', b: 'Copy the return address PawPoller showed. Back on the Tumblr apps page, open your app\'s settings (the gear), add it to <b>OAuth2 redirect URLs</b> (that box takes several, separated by spaces, so keep anything already there), and press <b>Save changes</b>. You only do this once.',
          img: { src: '/img/guides/tum/redirect-url.png', alt: 'Edit your application: the OAuth2 redirect URLs box at the bottom (the address and the key are blurred here)' } },
        { t: 'Approve PawPoller', b: 'Press <b>Connect for posting</b> again. On Tumblr, check you\'re logged in as the blog\'s owner and press <b>Allow</b>. The tab says <b>Tumblr connected — Connected as</b> you <b>· posts to</b> your blog. Close it; PawPoller renews the sign-in by itself from here.',
          img: { src: '/img/guides/tum/approve.png', alt: 'Tumblr asks to grant the app read and write access, showing which blog you are logged in with, and the Allow button' } },
        { t: 'Post something', b: 'Publish a piece and tick <b>Tumblr</b>. It appears on your blog with its picture, title, caption and tags. Posts from the <b>Posts</b> page take their pictures to Tumblr too.' },
      ],
      paste: 'Settings → Platforms → Tumblr → blog + OAuth Consumer Key (Connect), then the Consumer Secret and Connect for posting',
      renew: { when: 'Nothing to renew by hand', how: 'PawPoller renews the Tumblr sign-in itself. If you change your Tumblr password or remove the app\'s access, press <b>Connect for posting</b> again.' },
      notes: [
        '<b>Ratings.</b> Tumblr takes General and Mature work. <b>Adult</b> (explicit) work is greyed out — Tumblr bans it.',
        '<b>Mature work waits as a draft.</b> Tumblr doesn\'t let apps set its Mature label yet, so PawPoller saves a Mature piece as a <b>draft</b> and the result and the bell link to it. Open it on Tumblr, add the Mature label (and its categories) and publish. PawPoller asks for the label anyway and publishes by itself the day Tumblr starts keeping it.',
        'Sizes: pictures up to 20 MB, GIFs up to 10 MB, video up to 500 MB. A file that\'s too big greys Tumblr out before anything uploads. Music can\'t go to Tumblr from an app (Tumblr refuses audio uploads), so audio pieces are greyed out.',
        'Tumblr\'s daily limits: 250 posts, 250 pictures, 20 videos (60 minutes). Past one, PawPoller says "try again tomorrow" instead of retrying.',
        'Fixing a piece (caption, tags, rating) updates the Tumblr post in place and keeps its picture.',
        'Set up Tumblr before 4.60 with the four pasted values? They keep working. <b>Connect for posting</b> replaces them.',
        'Tumblr reports one "notes" number per post (likes + reblogs + replies combined).',
      ],
    },

    // ── Pixiv ────────────────────────────────────────────────
    pix: {
      kind: 'Analytics', difficulty: 'Involved',
      summary: 'Track views/bookmarks/comments on your Pixiv works.',
      need: ['A Pixiv account', 'A refresh token from a browser login'],
      steps: [
        { t: 'Get a refresh token', b: 'Pixiv has no simple token page — use a helper like <code>gppt</code> (<code>pip install gppt</code>) or a browser-based pixiv-token tool. It walks you through a Pixiv login and captures a <b>refresh token</b>.',
          img: { src: '/img/guides/pix/login.png', alt: 'pixiv\'s login page — the helper tool drives this same login and captures the refresh token' } },
        { t: 'Copy the refresh token', b: 'The long string the tool prints after you log in.' },
        { t: 'Connect in PawPoller', b: 'Paste the refresh token (and optionally your user id) in Settings.' },
      ],
      paste: 'Settings → Pixiv → Refresh token (+ user id)',
      renew: { when: 'Refresh tokens are long-lived and rotate automatically — PawPoller stores the rotated one', how: 'Only if it\'s revoked: run the token helper again to get a fresh refresh token.' },
      notes: ['This uses Pixiv\'s app API, so it polls gently to respect rate limits.'],
    },

    // ── Threads ──────────────────────────────────────────────
    thr: {
      kind: 'Analytics + posting', difficulty: 'Involved',
      summary: 'Track views/likes/reposts/replies on your Threads posts, and post words, pictures, GIFs and video.',
      need: ['A Threads account (public)', 'A free Meta developer app — the same one Instagram uses, if you have that too', 'A long-lived access token'],
      steps: [
        { t: 'Create (or open) a Meta developer app', b: 'On <b>My Apps</b> press <b>Create app</b>. Name it anything, and on the <b>Use cases</b> step tick <b>Access the Threads API</b> (tick <i>Manage messaging &amp; content on Instagram</i> at the same time if you want Instagram). No business portfolio is needed; finish the wizard. Already have the app? Open it and use <b>Add use cases</b>.',
          link: { label: 'developers.facebook.com/apps', url: 'https://developers.facebook.com/apps' },
          img: { src: '/img/guides/meta/create-app.png', alt: 'Create an app: the Use cases step, with Access the Threads API and Manage messaging &amp; content on Instagram' } },
        { t: 'Open the Threads use case', b: 'Dashboard &rarr; <b>Use cases</b> &rarr; <b>Customize</b> next to <i>Access the Threads API</i>. <code>threads_basic</code> is already in the permissions table. Adding <code>threads_manage_insights</code> is optional: on the app this guide was written from it was never added and the stats still arrive — that table is about App Review, not your own tester token. If you want a comment under your posts (4.56.0), also press <b>Add</b> next to <code>threads_manage_replies</code>.',
          img: { src: '/img/guides/meta/threads-permissions.png', alt: 'The Threads use case permissions table: threads_basic Ready for testing, the rest with an Add button' } },
        { t: 'Add the posting permission', b: 'To post from PawPoller, press <b>Add</b> next to <code>threads_content_publish</code> in the same table. Without it, Threads refuses every post and PawPoller says this permission is missing. Already connected? Make a new token afterwards (the step below) and paste it in again: an old token does not gain the permission.',
          img: { src: '/img/guides/meta/threads-permissions.png', alt: 'The Threads use case permissions table: threads_basic Ready for testing, the rest with an Add button' } },
        { t: 'Add yourself as a Threads Tester', b: 'On the use case\'s <b>Settings</b> tab press <b>Add or Remove Threads Testers</b> (it is the same page as <b>App roles &rarr; Roles</b>). <b>Add People</b> &rarr; pick <b>Threads Tester</b> under <i>Additional roles</i> &rarr; type your Threads username.',
          img: { src: '/img/guides/meta/roles-add-people.png', alt: 'Add people to your app: Instagram Tester and Threads Tester under Additional roles' } },
        { t: 'Accept the invite inside Threads', b: 'In the Threads app or on threads.net: <b>Settings &rarr; Account &rarr; Website permissions</b> &rarr; accept the tester invite. Until you do, the token generator will not list you.' },
        { t: 'Generate the long-lived token', b: 'Back on the use case\'s <b>Settings</b> tab, under <b>User Token Generator</b> your username now has a <b>Generate Access Token</b> button. Approve what it asks for, then copy the whole token — it is several hundred characters.',
          img: { src: '/img/guides/meta/threads-settings.png', alt: 'Threads use case Settings tab: display name, empty callback URLs, and the User Token Generator with a Generate Access Token button' } },
        { t: 'Connect in PawPoller', b: 'Settings &rarr; Platforms &rarr; Threads: paste the token, leave the user ID blank, press <b>Connect</b>. PawPoller reads your username back from the token — check it is the account you meant.',
          img: { src: '/img/guides/meta/pawpoller-threads-card.png', alt: 'PawPoller Settings, Threads card: access token, optional user id, Connect' } },
      ],
      paste: 'Settings → Threads → Access token (user id optional — leave blank)',
      renew: { when: 'Long-lived tokens last ~60 days', how: 'PawPoller auto-refreshes the token while it\'s polling. If it goes unused past ~60 days and lapses, generate a fresh one on the same Settings tab and paste it in — the app, tester role and use case all stay valid.' },
      notes: [
        'Do the whole setup on a <b>desktop</b> (not mobile) in <b>Microsoft Edge — or any browser that is NOT Chrome</b>. Chrome reliably breaks Meta\'s developer dashboard and token generator: the flow silently fails or the token never appears. Edge/Firefox work.',
        'Leave the app <b>Unpublished</b>. Development mode with your own account needs no App Review, and the Publish button stays greyed out until you add a privacy policy — you do not need one.',
        'Meta adds <b>Facebook Login for Business</b> and a <b>Manage everything on your Page</b> use case by itself. PawPoller never uses either; ignore them.',
        'Meta gates the API behind App Review for public use and removes adult content — for your own account in Development mode it works without review.',
      ],
    },

    // ── Instagram ────────────────────────────────────────────
    ig: {
      kind: 'Analytics + posting', difficulty: 'Involved',
      summary: 'Track views/reach/likes/comments/saves and post photos to Instagram.',
      need: ['A Business or Creator Instagram account', 'A free Meta developer app — the same one Threads uses, if you have that too', 'A long-lived access token', 'About 20 minutes, on a computer'],
      steps: [
        { t: 'Open Microsoft Edge or Firefox, not Chrome', b: 'Do every step on a computer, in any browser that is <b>not Chrome</b>. Chrome breaks Meta\'s token generator: the button does nothing and no error appears.' },
        { t: 'In the Instagram phone app, open Account type and tools', b: 'Your profile &rarr; <b>&#9776; menu</b> &rarr; <b>Settings and activity</b> &rarr; <b>Account type and tools</b>. Menu names vary a little between versions.' },
        { t: 'Tap Switch to professional account', b: 'Pick <b>Business</b> or <b>Creator</b>; either works. Skip connecting a Facebook Page. Personal accounts can\'t use the API at all. Already professional? Tick this off and go on.' },
        { t: 'Open Meta\'s My Apps page and sign in', b: 'Sign in with your Facebook account. If Meta asks you to register as a developer first, do that (stuck on a text-message code? see <b>Good to know</b>). You\'ll see <b>My Apps</b>.',
          link: { label: 'developers.facebook.com/apps', url: 'https://developers.facebook.com/apps' } },
        { t: 'Press Create app', b: 'Already have an app for PawPoller? Open it, press <b>Add use cases</b>, do step 7, then carry on from step 9.' },
        { t: 'Type any app name and press Next', b: 'Up to 30 characters, for example <i>My PawPoller</i>. The contact email is filled in for you.' },
        { t: 'Tick Manage messaging &amp; content on Instagram, then Next', b: 'The <b>Content management</b> filter on the left shortens the list. Want Threads too? Tick <i>Access the Threads API</i> as well; one app serves both.',
          img: { src: '/img/guides/meta/create-app.png', alt: 'Create an app: the Use cases step, with Access the Threads API and Manage messaging &amp; content on Instagram' } },
        { t: 'Skip the business portfolio and finish the wizard', b: 'Choose <b>I don\'t want to connect a business portfolio yet</b>, press <b>Next</b> through Requirements, then <b>Create app</b>. You\'ll land on the app\'s dashboard.' },
        { t: 'Open Use cases &rarr; Customize next to the Instagram use case', b: 'Left sidebar <b>Use cases</b>, then <b>Customize</b> beside <i>Manage messaging &amp; content on Instagram</i>. Meta opens the <b>API setup with Unified login</b> tab first.' },
        { t: 'Click the API setup with Instagram login tab', b: 'Not <i>Unified login</i> (PawPoller can\'t use its token yet), not <i>Facebook login</i> (needs a Facebook Page). A banner calls this tab "legacy": it still works, ignore it. You\'ll see your Instagram app name and <b>2. Generate access tokens</b>. <b>No such tab?</b> Meta no longer offers it to new apps (its guide of October 2026); see <i>Unified login</i> under Good to know.',
          img: { src: '/img/guides/meta/instagram-api-setup.png', alt: 'API setup with Instagram login: app name and id, section 1 messaging permissions, section 2 Generate access tokens with one tester account and a Generate token link' } },
        { t: 'Left sidebar: App roles &rarr; Roles, then Add People', b: 'A box called <i>Add people to your app</i> opens.' },
        { t: 'Pick Instagram Tester, type your Instagram username, press Add', b: 'It\'s under <i>Additional roles</i>. Your username now shows as <b>Pending</b>.',
          img: { src: '/img/guides/meta/roles-add-people.png', alt: 'Add people to your app: Instagram Tester and Threads Tester under Additional roles' } },
        { t: 'Accept the invite in Instagram', b: 'In a new tab, signed in as <b>that same</b> Instagram account: <b>Settings &rarr; Website permissions &rarr; Apps and websites &rarr; Tester invites</b> &rarr; <b>Accept</b>. Instagram doesn\'t notify you about it.',
          link: { label: 'instagram.com/accounts/manage_access', url: 'https://www.instagram.com/accounts/manage_access/' } },
        { t: 'Reload the Roles page in Meta', b: '<b>Pending</b> is gone and you\'re listed as an Instagram Tester. Still pending? The invite was accepted on a different Instagram account.',
          img: { src: '/img/guides/meta/roles-testers.png', alt: 'App roles: one Administrator, one Instagram Tester and one Threads Tester, with the Add People button' } },
        { t: 'Go back to API setup with Instagram login, section 2', b: '<b>Use cases &rarr; Customize &rarr; API setup with Instagram login</b>, then open <b>2. Generate access tokens</b>.' },
        { t: 'Press Add account and sign in to Instagram', b: 'Skip this if your account is already listed. Afterwards your account appears in the table with a <b>Generate token</b> link.' },
        { t: 'Press Generate token on your account\'s row', b: 'A window opens. If nothing happens, allow pop-ups for developers.facebook.com, or you are in Chrome (step 1).' },
        { t: 'Approve everything it asks for', b: 'It asks for the basic, insights, publishing, comments and messages permissions in one go. Turn none of them off: without publishing, stats work but every post is rejected.' },
        { t: 'Copy the whole token', b: 'It\'s several hundred characters. Meta may only show it once, so keep it somewhere safe until it\'s in PawPoller.' },
        { t: 'In PawPoller: Settings &rarr; Platforms &rarr; Instagram, paste it into Access token', b: 'Leave <b>User ID</b> blank; PawPoller works it out from the token.',
          img: { src: '/img/guides/meta/pawpoller-instagram-card.png', alt: 'PawPoller Settings, Instagram card: access token, optional user id, Connect' } },
        { t: 'Press Connect', b: 'The dot turns green and shows a username. Check it\'s the account you meant.' },
      ],
      paste: 'Settings → Instagram → Access token (user id optional — leave blank)',
      renew: { when: 'Long-lived tokens last ~60 days', how: 'PawPoller auto-refreshes it while polling. If it lapses, generate a fresh token in section 2 of <i>API setup with Instagram login</i> and paste it back in — the app, tester role and use case all stay valid.' },
      notes: [
        'You can skip Meta\'s sections <b>1</b> (messaging permissions), <b>3</b> (webhooks), <b>4</b> (business login) and <b>5</b> (App Review). The <b>Permissions and features</b> table is for App Review too: the token generator asks for all five scopes whatever it says.',
        'Every Instagram post <b>requires a photo</b> — there are no text-only posts. Instagram fetches the image from a public address, and PawPoller finds it one: your own server if you have one, otherwise the PawPoller relay (a public PawPoller server hosts the picture for 15 minutes), otherwise a temporary tunnel from your PC. Nothing to set up; see <b>Settings → Posting → Instagram image host</b> to switch either off or to download the tunnel helper.',
        'Leave the app <b>Unpublished</b>. Development mode with your own account needs no App Review, and the Publish button stays greyed out until you add a privacy policy — you do not need one. A public app for other users would need review and would likely be rejected for adult content.',
        'Stuck registering as a Meta developer (no text-message code, or a loop)? Stop requesting codes, then confirm your phone number in ordinary Facebook settings, where the code comes by email. The full list of fixes is in <code>docs/INSTAGRAM_SETUP.md</code> §1b.',
        '<details class="guide-later"><summary><b>Unified login — coming soon</b></summary>Meta now recommends <b>API setup with Unified login</b> and calls the Instagram-login tab "legacy". Apps that already have the Instagram-login tab keep it, with no end date announced, but <b>new apps only get Unified login</b> (Meta, October 2026). PawPoller can\'t use a Unified login token yet (it is a different kind of token, for a different Meta address), so a brand-new app can\'t connect Instagram until it does. When it lands, setup will be: connect your app to a <b>business portfolio</b> (it can stay unverified) &rarr; open <b>API setup with Unified login</b> &rarr; <b>Create new configuration</b> &rarr; <b>Create from template</b>, keeping <code>instagram_content_publish</code> &rarr; <b>Use this configuration</b> &rarr; in <b>Generate access tokens</b>, <b>Add account</b> as an Instagram Tester and accept the invite as above &rarr; <b>Generate token</b>, pick your business portfolio and only this Instagram account, keep publishing on, tick <b>I understand</b> and copy the token (shown once).</details>',
      ],
    },

    // ── Telegram ─────────────────────────────────────────────
    tg: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Broadcast art and story announcements to a Telegram channel you run, and track the reactions and subscribers they earn.',
      need: ['A Telegram channel you own', 'A bot made just for the channel (30 seconds in @BotFather) — not your notification bot', 'The bot added to the channel as an admin'],
      steps: [
        { t: 'Create a bot', b: 'Message <b>@BotFather</b> on Telegram and send <code>/newbot</code>. Give it a name and a username ending in <code>bot</code>. He replies with a <b>token</b> — a long string like <code>123456789:AAHk…</code>. That whole string is the token.',
          link: { label: '@BotFather', url: 'https://t.me/BotFather' },
          img: { src: '/img/guides/telegram/botfather-token.png', alt: 'BotFather replying Done with the new bot username and the HTTP API token, the token blurred' } },
        { t: 'Create your channel', b: 'In Telegram: <b>New Channel</b>. Public or private both work — a public channel gets a <code>@username</code>, a private one does not.' },
        { t: 'Add the bot as an admin', b: 'Channel &rarr; <b>Administrators</b> &rarr; <b>Add Admin</b> &rarr; your bot. ⚠ <b>Tick "Post Messages"</b> — admin rights are individual toggles, and a bot can be an admin and still not be allowed to post. This is the step people miss.',
          img: { src: '/img/guides/telegram/admin-rights.png', alt: 'Telegram\'s Add Bot sheet for a channel: the admin rights toggles with Manage Messages on and Add Bot as Admin at the bottom' } },
        { t: 'Post one message in the channel', b: 'Anything at all. An admin bot receives channel posts, which is how PawPoller can find the channel’s id for you.',
          img: { src: '/img/guides/telegram/channel-first-message.png', alt: 'The channel after the bot was added, with a plain Hello message typed so the bot can see the channel' } },
        { t: 'Connect in PawPoller', b: 'Settings &rarr; Telegram &rarr; paste the bot token, then press <b>🔍 Find my channel</b>. It fills the channel in. Then <b>Save &amp; send test</b> — a real message lands in the channel, and PawPoller tells you <i>which</i> channel it reached.',
          img: { src: '/img/guides/telegram/pp-found-testing.png', alt: 'PawPoller Settings, Telegram channel posting: Find my channel has found the channel and asks for Save and send test' } },
        { t: 'Publish a piece to it', b: 'Open any artwork or story in the Library, choose Telegram in <b>Publish to more</b>, and set the per-post options — blur, hashtags, caption, silent, pin — or leave the channel defaults. <b>Publish now</b> sends it; the post appears in the channel within seconds.',
          img: { src: '/img/guides/telegram/publish-telegram-options.png', alt: 'PawPoller\'s Telegram options panel for one piece: blur, hashtags, caption, forwarding, quality, silent, pin and link previews' } },
      ],
      paste: 'Settings → Telegram → Channel posting',
      renew: { when: 'Bot tokens don’t expire', how: 'Only if you revoke one with /revoke in BotFather — then paste the new token back in.' },
      notes: [
        '<b>Two bots, always.</b> If you also use PawPoller\'s Telegram notifications, that is a different bot: PawPoller refuses to let one token do both jobs, because a bot that is an admin of a channel can be mistaken for your private chat — and a digest once went public that way.',
        '⚠ <b>A private channel has no <code>@username</code>.</b> Its title is not a handle. It can only be reached by a numeric <code>-100…</code> id, which Telegram never shows you — that is what <b>Find my channel</b> fetches. A <code>t.me/+…</code> invite link is not a handle either, and a bot cannot join by invite link at all.',
        '⚠ <b>Typing a bare name is risky.</b> A bare word is treated as a public <code>@username</code>, and someone else may already own it. PawPoller now tells you which channel it actually reached, so check that name is yours.',
        '<b>Reactions are counted from the day you switch tracking on.</b> Telegram <i>pushes</i> reactions and offers no way to ask for them, so anything posted before then shows as <i>not counted</i> rather than as zero — a real absence of measurement, not an absence of interest.',
        '<b>No view counts, ever.</b> The eye-count you see on a channel post is not in the bot API at all. It is not a gap PawPoller can close later.',
        '<b>Posts are never edited.</b> Telegram’s API refuses to edit anything older than 48 hours, so PawPoller leaves a Telegram post alone and skips it when syncing corrections elsewhere.',
        '<b>Stories are announced, not posted.</b> A Telegram message caps at ~700 words, so a story goes out as a cover, a blurb, and links to where it is actually published.',
        '<b>Full control per piece.</b> Blur, hashtags, caption, forwarding, full quality, silent and pin can be set channel-wide in Settings and overridden on any single artwork or story.',
      ],
    },

    // ── e621 ─────────────────────────────────────────────────
    e621: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track score, favorites and comments on your e621 uploads.',
      need: ['An e621 account', 'An API key (not your password)'],
      steps: [
        { t: 'Open your API keys page', b: 'Log in to e621, then open the account menu (your name, top right) &rarr; <b>Manage API Keys</b> (or go straight to e621.net/api_keys).',
          link: { label: 'e621.net', url: 'https://e621.net/users/home' },
          img: { src: '/img/guides/e621/sign-in.png', alt: 'e621\'s Welcome sign-in box: Username, Password, Sign in' } },
        { t: 'Copy your API key', b: 'The page shows your <b>API key</b> — a long string tied to your account. This is <b>not</b> your login password.',
          img: { src: '/img/guides/e621/api-keys.png', alt: 'e621\'s API Keys page: the key (blurred here) in the Name/Key table and in the example-usage string' } },
        { t: 'Connect in PawPoller', b: 'Enter your e621 <b>username</b> and paste the <b>API key</b> in Settings.' },
      ],
      paste: 'Settings → e621 → Username + API key',
      renew: { when: 'API keys don\'t expire', how: 'Only if you regenerate/revoke it on e621 — paste the new key back in.' },
      notes: [
        'Analytics read the engagement on posts you <b>uploaded</b> (tags <code>user:&lt;you&gt;</code>); posting uploads a Library piece with your tags, rating and source, and it goes through e621\'s moderation queue.',
        'e621 exposes no view count, so <b>score</b> (up-votes minus down-votes, which can go negative) is the headline metric alongside favorites and comments.',
        'Polling is gentle by design — e621\'s API asks for about one request per second, which PawPoller respects.',
      ],
    },

    // ── FurryNetwork (4.28.1) ────────────────────────────────
    fn: {
      kind: 'Analytics + posting', difficulty: 'Medium',
      summary: 'Track views, favourites and comments across your FurryNetwork characters, and post artwork to them.',
      need: ['A FurryNetwork account', 'A desktop browser with DevTools (F12)'],
      steps: [
        { t: 'Log in on the website', b: 'Sign in at furrynetwork.com in your browser. The real page solves the reCAPTCHA that stops any app from logging in with a password.',
          link: { label: 'furrynetwork.com', url: 'https://furrynetwork.com' },
          img: { src: '/img/guides/fn/login.png', alt: 'FurryNetwork\'s Log in page: Email, Password, reCAPTCHA notice, LOG IN' } },
        { t: 'Find your refresh token', b: 'Press <b>F12</b> &rarr; <b>Application</b> (Chrome/Edge) or <b>Storage</b> (Firefox) &rarr; <b>Local Storage</b> &rarr; furrynetwork.com. FurryNetwork stores your login under the <code>token</code> key as <code>{"access_token":…,"refresh_token":…}</code> — click it and copy the <code>refresh_token</code> value. (Or: the <b>Network</b> tab &rarr; the <code>oauth/token</code> response.)',
          img: { src: '/img/guides/fn/devtools-local-storage.png', alt: 'FurryNetwork with DevTools open on Application → Local Storage → furrynetwork.com, the token and user keys named, their values blurred here' } },
        { t: 'Connect in PawPoller', b: 'Paste the refresh token in Settings. The email is optional — only a label if the token carries no name.' },
      ],
      paste: 'Settings → Platforms → FurryNetwork → Refresh token',
      renew: { when: 'Only if the token is revoked (a password change, or "log out everywhere")', how: 'PawPoller renews the token itself on every poll; paste a fresh one from Local Storage if polling stops.' },
      notes: [
        'Email + password sign-in is <b>gone</b>: FurryNetwork put its login behind a reCAPTCHA no app can pass, so the token is the only way in.',
        'Work is grouped by <b>character</b>; PawPoller polls and posts across all of yours.',
      ],
    },

    // ── Furbooru (4.28.1) ────────────────────────────────────
    fbr: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Track score, faves and comments on your Furbooru uploads, and post artwork with the site\'s rules checked first.',
      need: ['A Furbooru account', 'Your API key (posting; optional for analytics)'],
      steps: [
        { t: 'Find your API key', b: 'Log in to Furbooru, open <b>Account &rarr; Settings</b>, and under <b>API Key</b> press <b>Click to show</b> and copy the key. It is not your password.',
          link: { label: 'furbooru.org', url: 'https://furbooru.org' },
          img: { src: '/img/guides/fbr/api-key.png', alt: 'Furbooru Account Settings, the API Key section with the key revealed and blurred here' } },
        { t: 'Connect in PawPoller', b: 'Enter your Furbooru <b>username</b> and paste the <b>API key</b> in Settings. The username alone is enough for analytics — the read API is public.' },
        { t: 'Read the rules once', b: 'Furbooru asks every uploader to read the site rules and check the Do-Not-Post list. PawPoller checks the credited artist against that list before every post and refuses with the artist\'s own conditions when they have claimed one.',
          link: { label: 'Rules + DNP list', url: 'https://furbooru.org/pages/rules' } },
      ],
      paste: 'Settings → Platforms → Furbooru → Username + API key',
      renew: { when: 'API keys don\'t expire', how: 'Only if you regenerate it on Furbooru — paste the new key back in.' },
      notes: [
        'Every upload gets a <b>rating tag</b> (safe / questionable / explicit from the piece\'s rating), the artist as <code>artist:name</code>, tags with spaces, and needs five or more tags — the site\'s own tagging rules, applied before anything is sent.',
        'A Do-Not-Post claim of <i>Artist Upload Only</i> or <i>With Permission Only</i> stops the post. If you have the artist\'s permission, or are the commissioner where their conditions allow it, set <code>dnp_ack</code> in the piece\'s Furbooru options and post again.',
        'Tags on Furbooru are communal — edit them on the site, not from PawPoller.',
      ],
    },

    // ── Rule34.xxx (4.65.0, spec 028 US6) ────────────────────
    r34: {
      kind: 'Analytics only', difficulty: 'Easy',
      summary: 'Follow score and comments on your Rule34 uploads, and (with Track) posts other people upload with your artist tag or your characters. PawPoller never posts to Rule34.',
      need: ['A Rule34.xxx account', 'Your API key and user id (Rule34 now asks for both, even to read)'],
      steps: [
        { t: 'Find your API key', b: 'Log in to Rule34.xxx and open <b>My Account &rarr; Options</b>. Under <b>API Access Credentials</b> you will see an API key and a user id (a number). Copy both.',
          link: { label: 'rule34.xxx', url: 'https://rule34.xxx' } },
        { t: 'Connect in PawPoller', b: 'In Settings &rarr; Platforms &rarr; Rule34.xxx, enter your Rule34 <b>username</b>, paste the <b>API key</b> and the <b>user id</b>, then press <b>Connect</b>.' },
        { t: 'Choose what to follow', b: 'In Settings &rarr; Accounts, press <b>Track</b> on the Rule34 account to add your artist tag and your characters. Posts by other people land under <b>Found on Rule34</b>, apart from your own uploads.' },
      ],
      paste: 'Settings → Platforms → Rule34.xxx → Username + API key + user id',
      renew: { when: 'API keys don\'t expire', how: 'Only if you make a new key on Rule34 — paste it back in.' },
      notes: [
        'Rule34 shares a <b>score</b> and a <b>comment count</b> for each post. It does not share views or favourites, so those stay blank rather than reading as zero.',
        'Posting to Rule34 is done by hand on the site; PawPoller only reads it.',
      ],
    },

    // ── Podcast feed (4.28.1) ────────────────────────────────
    pod: {
      kind: 'Posting', difficulty: 'Medium',
      summary: 'A podcast feed PawPoller serves itself — publish audio pieces to it and they appear on Spotify, Apple Podcasts and everywhere else.',
      need: ['A server install with a public address', 'An email address for the feed\'s owner line'],
      steps: [
        { t: 'Give the server a public address', b: 'Podcast directories fetch the feed from the internet, so the server needs <code>IG_PUBLIC_BASE_URL</code> set — the same setting the Instagram host uses. The Podcasts page says so until it is.' },
        { t: 'Make a feed', b: 'Open <b>Podcasts</b> (under Your works), click <b>New feed</b> and fill in the title, address, author, owner email, category and whether it is explicit.' },
        { t: 'Publish an episode', b: 'Publish any audio piece from the Library and pick the feed as a target, the way you would a Telegram channel. The piece\'s poster becomes the episode art and an adult-rated piece is marked explicit.' },
        { t: 'Submit the feed once', b: 'Copy the feed address (<code>/feed/&lt;slug&gt;.xml</code>) into Apple Podcasts Connect, Spotify for Creators, Amazon Music and Pocket Casts. From then on every episode you publish appears there on its own.',
          link: { label: 'Spotify for Creators', url: 'https://creators.spotify.com' } },
      ],
      paste: 'Podcasts page → New feed (no credentials — PawPoller is the host)',
      renew: { when: 'Nothing expires', how: 'The audio streams from your own Library; keep the server\'s public address stable, since the directories cache it.' },
      notes: [
        'Nothing is uploaded anywhere: the directories read your feed and the audio streams from the server.',
        'The owner email goes in the feed\'s owner tag, which directories use to verify ownership — it is never shown in PawPoller\'s logs.',
        'Feed art falls back to the newest episode\'s poster when the feed has none of its own.',
      ],
    },

    // ── SoundCloud (4.28.1) ──────────────────────────────────
    sc: {
      kind: 'Analytics + posting', difficulty: 'Involved',
      summary: 'Track your tracks\' plays, likes and comments, and publish audio pieces as tracks.',
      need: ['A SoundCloud account with an <b>Artist Pro</b> subscription', 'API access granted through SoundCloud\'s request form', 'The app\'s client id and secret'],
      steps: [
        { t: 'Request API access', b: 'SoundCloud only hands out API access on request. Fill in the developer request form; approval is case by case and can take weeks.',
          link: { label: 'SoundCloud API request', url: 'https://soundcloud.com/you/apps' } },
        { t: 'Register the redirect URI', b: 'Once approved, open the app\'s settings on SoundCloud and add the redirect URI PawPoller shows after Connect. SoundCloud only redirects back to an address registered on the app.' },
        { t: 'Paste the credentials', b: 'Copy the app\'s <b>client id</b> and <b>client secret</b> into Settings.' },
        { t: 'Approve PawPoller', b: 'Click <b>Connect &amp; authorise</b>; SoundCloud opens in your browser, you approve once, and polling starts.' },
      ],
      paste: 'Settings → Platforms → SoundCloud → Client id + Client secret, then Connect & authorise',
      renew: { when: 'Tokens refresh themselves', how: 'If polling stops, click <b>Re-authorise</b> on the SoundCloud card and approve again.' },
      notes: [
        'SoundCloud does <b>not</b> allow adult audio: an adult-rated piece is refused before anything is sent; a mature one goes through.',
        'The poster image becomes the track\'s cover.',
      ],
    },

    // ── Toyhouse (spec 062) ──────────────────────────────────
    th: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Post artwork to your Toyhouse characters, and track each image\'s and character\'s favourites and comments.',
      need: ['A Toyhouse account with at least one character'],
      steps: [
        APP_FIRST('Toyhouse'),
        { t: 'Add Toyhouse', b: 'On the <b>Accounts</b> page, add a Toyhouse account and type your Toyhouse username.' },
        { t: 'Sign in', b: 'Press <b>Sign in</b>. Toyhouse\'s own sign-in page opens. Sign in there and the window closes by itself.' },
        { t: 'No Sign in button? Sign in on the website', b: 'Sign in at toyhou.se in your own browser.',
          link: { label: 'toyhou.se', url: 'https://toyhou.se/~account/login' } },
        ...cookieSteps('Toyhouse', 'the cookie named <code>laravel_session</code>', {}),
        { t: 'Paste it in PawPoller', b: 'On the <b>Accounts</b> page, press <b>🔑 Sign in</b> on the Toyhouse account and paste the <code>laravel_session</code> value into the <code>th_cookie</code> box, then save.' },
        { t: 'Pick characters when you post', b: 'When you post a piece, tick Toyhouse, open its <b>Override</b>, and tick the characters the image belongs to.' },
      ],
      paste: 'Accounts → Toyhouse → Sign in (or the laravel_session cookie)',
      renew: { when: 'When Toyhouse signs you out', how: 'Press Sign in on the Accounts page again, or paste a fresh laravel_session cookie.' },
      notes: [
        'Toyhouse shows no view counts, so PawPoller tracks favourites and comments.',
        'Content flags are filled in from the piece\'s rating and tags: Adult is marked Explicit, Mature is marked Mild. Mature or Adult work tagged as showing someone underage is refused, as Toyhouse\'s rules require.',
        'No "Posted via PawPoller" line is added on Toyhouse.',
      ],
    },
    pat: {
      kind: 'Analytics + posting', difficulty: 'Easy',
      summary: 'Post General and Mature work behind the Patreon tiers you pick, and see your members, money and each tier\'s numbers.',
      need: ['A Patreon creator page'],
      steps: [
        APP_FIRST('Patreon'),
        { t: 'Add Patreon', b: 'On the <b>Accounts</b> page, add a Patreon account. Type your page name: the part after <code>patreon.com/</code> in your page\'s address.' },
        { t: 'Sign in', b: 'Press <b>🔑 Sign in</b>. Patreon\'s own sign-in page opens. Sign in there and the window closes by itself. PawPoller uses that same sign-in, so signing out of Patreon in that window signs PawPoller out too.' },
        { t: 'Check it\'s your page', b: 'PawPoller checks the page you signed in to has the name you typed. If it doesn\'t, nothing is saved and you are told which page it found.' },
        { t: 'Pick who sees each piece', b: 'When you post a piece, tick Patreon, open its <b>Override</b>, and pick who can see it: your Patreon default, everyone, all paying members, or only the tiers you tick.' },
        { t: 'Choose the rest (optional)', b: 'In the same place you can put the pictures in the gallery or in the text of the post, add a caption under the main picture, and, for General artwork, let Patreon publish it at a set time or pick a date it becomes public.' },
      ],
      paste: 'Accounts → Patreon → Sign in',
      renew: { when: 'When Patreon signs you out', how: 'Press Sign in on the Accounts page again.' },
      notes: [
        'Art already on your Patreon page can come into your Library. After PawPoller has read your page, open the Library, choose <b>Discovered</b>, and press <b>Import</b> on a Patreon picture post (or import them all). The row says who the post is for.',
        'Patreon gives no rating for a post, so each imported piece says <b>Needs rating</b>. Open it and press General, Mature or Adult (or tick several in the Library and use <b>Set rating</b>). Until then it can\'t be posted or merged.',
        'A piece imported from a paid post remembers who it was for, and PawPoller tells you it was a paid post before you send it anywhere else. Text posts, polls and video posts are not imported.',
        'Patreon takes General and Mature work from PawPoller. Mature work can only go to paid tiers. Adult work is not sent to Patreon.',
        'The title, tags and cover of a post are public on Patreon whatever the tier, so pick a cover without nudity.',
        'Your supporters are shown as totals only: how many, per tier, and the money Patreon shows you. PawPoller never stores who they are.',
        'Patreon shows no view counts, so PawPoller tracks likes and comments. New comments arrive in your Inbox.',
        'Lists, quotes, links, underlining and dividers in your text keep their look on Patreon. The alt text you gave a General piece goes with each picture.',
        'If you let Patreon publish a post at a set time, change or cancel it on Patreon: PawPoller has handed it over.',
        'PawPoller sends Patreon posts one at a time, about a minute and a half apart, so a batch takes a while.',
        'Patreon support is new and still being tested on real pages.',
      ],
    },

    // ── Newgrounds (4.28.1) ──────────────────────────────────
    ng: {
      kind: 'Analytics + posting', difficulty: 'Medium',
      summary: 'Track your Art, Audio and Movie Portal submissions, and publish artwork, audio and video pieces as new projects.',
      need: ['A Newgrounds account', 'A desktop browser with DevTools (F12)'],
      steps: [
        APP_FIRST('Newgrounds'),
        { t: 'Sign in on the website', b: 'Newgrounds has no API, so PawPoller uses your browser session. Log in at newgrounds.com.',
          link: { label: 'newgrounds.com', url: 'https://www.newgrounds.com' },
          img: { src: '/img/guides/ng/sign-in.png', alt: 'Newgrounds Passport: Username or Email, Password, Sign In With Newgrounds' } },
        { t: 'Enter the emailed code if asked', b: 'On a browser Newgrounds has not seen before it e-mails a verification code and waits for it here. Type it in and the session is yours.',
          img: { src: '/img/guides/ng/verify-code.png', alt: 'Newgrounds Passport asking for the Authentication Code it e-mailed (address blurred here)' } },
        { t: 'Copy the cookie header', b: 'Press <b>F12</b> &rarr; <b>Network</b>, reload the page, click the top <b>Doc</b> request (newgrounds.com), and under <b>Request Headers</b> copy the whole value of <code>cookie</code>.',
          img: { src: '/img/guides/ng/network-cookie.png', alt: 'Newgrounds with DevTools open on Network → the document request → Request Headers, the whole cookie value blurred here' } },
        { t: 'Connect in PawPoller', b: 'In Settings, open <b>Other ways to connect</b> under Newgrounds and paste the cookie header.' },
      ],
      paste: 'Settings → Platforms → Newgrounds → Cookie header (or Browser login)',
      renew: { when: 'When the session expires or you log out', how: 'Sign in again and paste a fresh cookie header.' },
      notes: [
        'Every new submission goes <b>Under Judgment</b> first, as all Newgrounds submissions do; the poller reports what the public decided.',
        'Newgrounds takes every rating, up to A.',
        'mp3 uploads must be sampled at <b>44.1 kHz</b>.',
        'Formats per portal, from the site\'s submit menu: art webp / gif / jpg / png; audio mp3 / m4a / ogg; animation mp4 / mov / wmv.',
      ],
    },

    // ── YouTube (4.28.1) ─────────────────────────────────────
    yt: {
      kind: 'Analytics + posting', difficulty: 'Involved',
      summary: 'Track your channel\'s views, likes, comments and subscribers, and upload video pieces with the poster as the thumbnail.',
      need: ['A Google account with a YouTube channel', 'Your own Google Cloud project'],
      steps: [
        { t: 'Make a Google Cloud project', b: 'In Google Cloud, create a project and enable the <b>YouTube Data API v3</b>.',
          link: { label: 'Google Cloud console', url: 'https://console.cloud.google.com/apis/library/youtube.googleapis.com' } },
        { t: 'Configure the consent screen', b: 'Set up the OAuth consent screen and add yourself as a <b>test user</b>.' },
        { t: 'Create the OAuth client', b: 'Make a <b>Web application</b> OAuth client. After Connect, PawPoller shows the redirect URI to add as an authorised redirect URI on that client.' },
        { t: 'Paste and authorise', b: 'Copy the client id and secret into Settings, click <b>Connect &amp; authorise</b>, and approve PawPoller in your browser.' },
      ],
      paste: 'Settings → Platforms → YouTube → Client id + Client secret, then Connect & authorise',
      renew: { when: 'Every 7 days while the consent screen is in Testing', how: 'Click <b>Re-authorise</b> on the YouTube card. Publishing the consent screen stops the weekly expiry.' },
      notes: [
        'Uploads from a project that has not passed YouTube\'s <b>API compliance audit</b> stay <b>private</b> whatever you ask for. PawPoller uploads, sets the thumbnail, tells you what YouTube set, and you flip each one public in Studio.',
        'YouTube does not allow sexually explicit content: an adult-rated piece is refused before anything is sent.',
      ],
    },

    // ── Facebook Pages (spec 022, 4.57.0) ────────────────────
    fb: {
      kind: 'Posting + analytics', difficulty: 'Involved',
      summary: 'Post your art, GIFs, videos and updates to a Facebook Page you run, see each post\'s views, reactions, comments and shares, and answer comments from the Inbox.',
      need: [
        'A Facebook <b>Page</b> you manage — apps can\'t post to a personal profile',
        'A free Meta developer app — the same one you use for Instagram or Threads is fine',
        'About 15 minutes, on a computer (not a phone)',
        'A web address for a privacy policy, which Facebook asks for before your posts can be public. PawPoller\'s own page works: <code>https://pawpoller.com/privacy/</code>',
      ],
      steps: [
        { t: 'Make sure you have a Page', b: 'On Facebook, open <b>Pages</b> in the menu. If your Page is listed under <i>Pages you manage</i>, you\'re set. If not, press <b>Create Page</b> and follow Facebook\'s steps. You need full control of the Page (Facebook calls it <i>Facebook access</i>).',
          link: { label: 'facebook.com/pages', url: 'https://www.facebook.com/pages/?category=your_pages' } },
        { t: 'Open your Meta developer app', b: 'Go to <b>My Apps</b> on Meta for Developers. If you already made an app for Instagram or Threads, open it. If not, press <b>Create app</b>, give it any name, and finish the steps. You don\'t need a business portfolio.',
          link: { label: 'developers.facebook.com/apps', url: 'https://developers.facebook.com/apps' } },
        { t: 'Add the Pages permissions', b: 'In the app, open <b>Use cases</b>. Find <b>Manage everything on your Page</b> (if it isn\'t there, press <b>Add use cases</b> and choose it) and press <b>Customize</b>. On the <b>Permissions</b> list, press <b>Add</b> next to each of these six: <code>pages_show_list</code>, <code>pages_read_engagement</code>, <code>pages_manage_posts</code>, <code>read_insights</code>, <code>pages_read_user_content</code> and <code>pages_manage_engagement</code>. The first three let PawPoller post; <code>read_insights</code> brings back views and reactions, <code>pages_read_user_content</code> brings comments into your Inbox, and <code>pages_manage_engagement</code> lets you reply to them. If Meta says the permission is also used by another use case (Instagram, say), press <b>Add</b> again. Each one then says <b>Ready for testing</b>. If Meta says <i>Sorry, something went wrong</i>, press <b>Add</b> again; it sometimes takes a couple of tries.',
          img: { src: '/img/guides/fb/use-case-permissions.png', alt: 'The Pages permissions list: each of the six permissions says Ready for testing' } },
        { t: 'Copy your App ID and App secret', b: 'In the left menu open <b>App settings &rarr; Basic</b>. Copy the <b>App ID</b>. Next to <b>App secret</b> press <b>Show</b>; Facebook asks for your password, then shows it. Copy it too, and keep this tab open until you\'ve connected.',
          img: { src: '/img/guides/fb/app-id-secret.png', alt: 'App settings, Basic: the App ID box (blurred here) and the App secret box with its Show button' } },
        { t: 'Open Graph API Explorer', b: 'This is Meta\'s page for making tokens. On the right, set <b>Meta App</b> to your app. Leave <b>User or Page</b> as it is: it makes a token for you, which is what PawPoller needs.',
          link: { label: 'Graph API Explorer', url: 'https://developers.facebook.com/tools/explorer/' },
          img: { src: '/img/guides/fb/explorer.png', alt: 'Graph API Explorer\'s right-hand panel: Meta App set to the app, and the permissions listed under Permissions' } },
        { t: 'Choose the six permissions', b: 'Under <b>Permissions</b>, click <b>Add a Permission</b>, type <code>pages_show_list</code> and pick it from the list. Do the same for the other five: <code>pages_read_engagement</code>, <code>pages_manage_posts</code>, <code>read_insights</code>, <code>pages_read_user_content</code> and <code>pages_manage_engagement</code>. (<code>read_insights</code> sits further down the list, under <b>Other</b>: scroll down inside the list to find it.) You should see <b>6 options selected</b>. Only the permissions you added in step 3 appear; if one is missing, go back and add it there. (There is no separate video permission any more: <code>pages_manage_posts</code> covers videos.)' },
        { t: 'Make the token', b: 'Press <b>Generate Access Token</b>. A Facebook window opens. If it says <i>Switching accounts</i>, press <b>Continue</b> (that happens when you were using Facebook as your Page). Press <b>Continue as</b> yourself.',
          img: { src: '/img/guides/fb/continue-as.png', alt: 'Facebook\'s window: Continue as you? with Cancel and Continue' } },
        { t: 'Choose your Page', b: 'Choose <b>Opt in to current Pages only</b>, tick your Page, and press <b>Continue</b>. Facebook shows what the app will be allowed to do on that Page: press <b>Save</b>, then <b>Got it</b>. Back in the Explorer, the long token is now in the <b>Access Token</b> box. Copy it.',
          img: { src: '/img/guides/fb/choose-pages.png', alt: 'Choose the Pages: Opt in to current Pages only is selected and the Page is ticked (its number blurred here)' } },
        { t: 'Connect in PawPoller', b: 'Go to <b>Settings &rarr; Platforms &rarr; Facebook</b>. Paste the token, the App ID and the App secret, and press <b>Find my Pages</b>. Pick your Page from the list and press <b>Connect</b>. You\'ll see <b>Connected — posting to</b> and your Page\'s name. (Connecting a second Page, or one for another persona? Add it from <b>Settings &rarr; Accounts</b> instead.)',
          img: { src: '/img/guides/fb/pawpoller-card.png', alt: 'PawPoller\'s Facebook card: Token from Graph API Explorer, App ID, App secret, and the Find my Pages button' } },
        { t: 'Make your posts public', b: 'While your Meta app is in <b>Development mode</b>, only you can see what it posts: everyone else sees an empty Page. To fix that, open <b>App settings &rarr; Basic</b> and fill in <b>Privacy policy URL</b> and <b>User data deletion</b> (choose <i>Data deletion instructions URL</i>); <code>https://pawpoller.com/privacy/</code> works for both. Add a <b>Terms of Service URL</b> if you like (<code>https://pawpoller.com/terms/</code>), set <b>Category</b> to <b>Business and pages</b>, upload any square picture as the <b>App icon</b>, and press <b>Save changes</b>.',
          img: { src: '/img/guides/fb/go-live-settings.png', alt: 'App settings, Basic: Privacy policy URL, Terms of Service URL, the data deletion URL, an app icon and the Business and pages category filled in' } },
        { t: 'Publish the app', b: 'Go to the app\'s <b>Dashboard</b> and open <i>Check that all requirements are met, then publish your app</i> (or <b>Publish</b> in the left menu). When it says <i>All required app settings are complete</i>, press <b>Publish</b>. Facebook confirms <i>Your app was successfully published</i>, and everything you\'ve posted becomes visible to everyone, the posts from before included.',
          img: { src: '/img/guides/fb/publish.png', alt: 'The Publish page: All required app settings are complete, the app\'s use cases listed, and the Publish button' } },
        { t: 'Check it works', b: 'On the <b>Accounts</b> list press <b>Test</b> next to the Facebook account. Then publish a piece and tick Facebook — it shows up on your Page within a few seconds. Open <b>Facebook</b> in the menu and press <b>Poll Now</b>: your posts appear with their views, reactions, comments and shares.' },
      ],
      paste: 'Settings → Platforms → Facebook → token + App ID + App secret, then Find my Pages and Connect',
      renew: { when: 'The Page token doesn\'t expire', how: 'It only stops if you change your Facebook password, remove the app, or stop managing the Page. If that happens, make a new token in Graph API Explorer (steps 5–8) and connect again.' },
      notes: [
        'Do the Meta steps on a <b>desktop</b>, in <b>Edge or Firefox</b> — Chrome often breaks Meta\'s developer pages.',
        'Publishing the app (steps 10–11) only makes what <i>you</i> post public. It doesn\'t let anyone else use your app: other people could only post through it after Meta\'s App Review, which you don\'t need for your own Page.',
        'PawPoller keeps only the Page token. The App secret is used once, to swap the short token for one that doesn\'t expire, and is never saved.',
        'Facebook\'s rules don\'t allow sexual content or most nudity, so only <b>general</b>-rated work can go to Facebook. Mature and adult pieces are greyed out with the reason.',
        'Photos can be up to 10 MB (bigger ones are shrunk for you, and WebP is turned into JPEG). GIFs go up as short videos, so they keep moving. Videos can be up to 1 GB.',
        'Run more than one Page? Connect each as its own account and choose which one when you publish.',
        'PawPoller checks your Page every few hours: views, reactions (with the kinds — like, love and so on), comments and shares for every post, including ones you made on Facebook itself, plus your Page\'s followers. A number Facebook doesn\'t give shows as <i>not available</i>, not 0.',
        'New comments land in the <b>Inbox</b>. Press <b>Reply</b> there and your answer appears under the comment, posted as your Page.',
        '<b>Connected before 4.59?</b> Add <code>read_insights</code>, <code>pages_read_user_content</code> and <code>pages_manage_engagement</code> (step 3), make a new token with all six (steps 5–8) and connect again. Until then the Facebook dashboard says which permission is missing.',
      ],
    },

    // ── Picarto (spec 013, 4.46.0) ───────────────────────────
    pic: {
      kind: 'Analytics', difficulty: 'Easy',
      summary: 'Watch your Picarto channel grow: lifetime views, followers, subscribers, when you were last live, and your recorded streams.',
      need: ['Your Picarto channel name — nothing else (no password, no login)'],
      steps: [
        { t: 'Find your channel name', b: 'Open your channel on Picarto. Your channel name is the last part of the address in your browser: in <code>picarto.tv/YourName</code> it is <b>YourName</b>.',
          link: { label: 'picarto.tv', url: 'https://picarto.tv' } },
        { t: 'Paste it into PawPoller', b: 'Go to <b>Settings → Platforms → Picarto</b> and type or paste the name into <b>Channel name</b>.' },
        { t: 'Click Save', b: 'PawPoller checks with Picarto that the channel exists. You will see <b>Saved — found the channel …</b> with the name spelled the way Picarto spells it, or a message saying no channel by that name was found.' },
        { t: 'Click Poll now', b: 'Click <b>Picarto Poll Now</b>. After a few seconds your numbers appear on the <b>Picarto</b> dashboard.' },
      ],
      paste: 'Settings → Platforms → Picarto → Channel name, then Save',
      renew: { when: 'Nothing expires', how: 'If you rename your channel on Picarto, type the new name into Settings and click <b>Save</b> again.' },
      notes: [
        'The dashboard shows your lifetime channel views, followers and subscribers, a chart of how they change over time, and whether you are live now or when you were last live.',
        'Recorded streams only appear if <b>recording</b> is turned on for your channel — it is a Picarto premium feature. Without it, the recordings list stays empty, and that is normal.',
        'Picarto does not count views on individual recordings, so PawPoller does not show a view number for them.',
        'Adult (18+) channels work exactly the same.',
      ],
    },

    // ── Twitch (spec 045) ────────────────────────────────────
    ttv: {
      kind: 'Analytics', difficulty: 'Medium',
      summary: 'Watch your Twitch channel — when you are live, your past broadcasts and clips — and post to your other sites the moment you go live. PawPoller never posts to Twitch itself.',
      need: ['A Twitch account with two-step sign-in turned on (Twitch asks for it before you can make an app key)',
             'About five minutes'],
      steps: [
        { t: 'Open the Twitch developer page', b: 'Sign in with your Twitch account. Twitch calls the key PawPoller needs an <b>application</b>; making one is free.',
          link: { label: 'dev.twitch.tv/console/apps', url: 'https://dev.twitch.tv/console/apps' } },
        { t: 'Click Register Your Application', b: 'A short form opens.' },
        { t: 'Fill in the form', b: '<b>Name</b>: anything, for example <code>PawPoller for YourName</code>. <b>OAuth Redirect URLs</b>: the address you open PawPoller at, followed by <code>/api/ttv/auth/callback</code> — on this computer that is usually <code>http://localhost:8420/api/ttv/auth/callback</code>. <b>Category</b>: Analytics Tool. <b>Client Type</b>: Confidential.' },
        { t: 'Click Create, then Manage', b: 'You will see your new app\'s page.' },
        { t: 'Copy the Client ID', b: 'Paste it into <b>Settings → Platforms → Twitch → Twitch app Client ID</b>.' },
        { t: 'Click New Secret and copy it', b: 'Paste it into <b>Twitch app Client Secret</b>. Twitch shows the secret only once — if you lose it, click New Secret again.' },
        { t: 'Type your channel name and click Save', b: 'Your channel name is the last part of your address: in <code>twitch.tv/yourname</code> it is <b>yourname</b>. You will see <b>Saved — found the channel …</b>.' },
        { t: 'Optional: click Connect Twitch', b: 'Twitch keeps your followers, subscribers and Bits private. Connecting lets PawPoller read them (it cannot post or change anything). Approve in the Twitch tab that opens.' },
        { t: 'Set up go-live posts', b: 'Open the <b>Twitch</b> page. Under <b>Go-live posts</b>, switch on <b>Post when I go live</b>, tick the sites to post to, write what each should say, and click <b>Save</b>.' },
      ],
      paste: 'Settings → Platforms → Twitch → Client ID, Client Secret, Channel name, then Save',
      renew: { when: 'Nothing expires on its own', how: 'If Twitch stops accepting the key (you made a new secret, or deleted the app), paste the new secret into Settings and click <b>Save</b>. If followers stop updating, click <b>Connect Twitch</b> again.' },
      notes: [
        '<b>Show me first</b> is on to begin with: when you go live, PawPoller sends you a Telegram message with <b>Post</b> and <b>Skip</b> buttons (if Telegram is set up), and a note in the bell. Nothing is posted until you tap Post. It lapses when the stream ends, or after two hours.',
        'Your words can include <code>{title}</code>, <code>{game}</code>, <code>{link}</code> and <code>{name}</code>. PawPoller fills them in from the stream — it never writes anything for you.',
        'If your stream drops and you restart within the cool-down (15 minutes to begin with), it counts as the same stream, so nothing is posted twice.',
        'On a hosted PawPoller, Twitch tells it the moment you go live. On your own computer, PawPoller checks every minute while it is open — leave it running while you stream.',
        'A stream Twitch marks as mature is not posted to Facebook, Threads or Instagram unless you tick that site\'s "Post here even when the stream is marked mature".',
        'When the stream ends, PawPoller can change the post to your "when it ends" words on Discord, Mastodon and Telegram. The other sites can\'t be edited this way, so their posts stay as they were. It never deletes a post.',
        'Go-live posts are new and still being tested on real streams.',
      ],
    },

    // ── Trello (commissions board, spec 005) ─────────────────
    // Not a publishing platform, so it has no entry in PLATFORMS and does not
    // appear on the Getting Started hub. Reached from Settings → Trello and from
    // the Connect button on the commissions board.
    // Not a site: moving a whole PawPoller into a hosted seat or onto a new computer (4.71.0, spec 035).
    // 4.75.0 (spec 036): leads with sending straight to the seat with its move code; the moving file
    // is the fallback ("If sending doesn't work").
    move: {
      title: 'Moving to a hosted seat', kind: 'Moving your PawPoller', difficulty: 'Easy',
      summary: 'Send your whole library, history and site logins straight into your hosted seat with a one-time code.',
      need: ['Your old PawPoller, updated to the latest version', 'Your hosted seat, signed in',
             'Both open at once: on two screens, or two tabs'],
      steps: [
        { t: 'Open Settings on your hosted seat',
          b: 'Sign in to your hosted seat, open <b>Settings</b> and go to <b>Moving to another PawPoller</b>.' },
        { t: 'Show a code',
          b: 'Under <b>Receive a move</b>, press <b>Show a code</b>. A code like <code>yourseat-7KQ4-M9ZD-2HPX</code> ' +
             'appears. It works once, for 30 minutes.' },
        { t: 'Open Settings on your old PawPoller',
          b: 'On the PawPoller you\'ve been using, open <b>Settings</b> and go to <b>Moving to another PawPoller</b>.' },
        { t: 'Type the code',
          b: 'Under <b>Send to my hosted seat</b>, type the code and press <b>Next</b>. Capitals, spaces and dashes ' +
             'don\'t matter.' },
        { t: 'Check the address',
          b: 'PawPoller shows your seat\'s address and asks <b>Is this your seat?</b> If it is, press ' +
             '<b>Yes, send it</b>.' },
        { t: 'Wait for the send',
          b: 'A bar shows the progress. A big library can take a while on home internet. If your internet drops, ' +
             'it carries on by itself; if PawPoller was closed, press <b>Carry on sending</b>.' },
        { t: 'See the old copy pause',
          b: 'A banner says <b>This copy of PawPoller has moved and is paused</b>. It stops checking your sites ' +
             'and posting, so the two copies don\'t trip over each other. Nothing is deleted.' },
        { t: 'Bring it in on your seat',
          b: 'Back on your seat, <b>Receive a move</b> says your old PawPoller has arrived. Press <b>Bring it in</b>, ' +
             'read what\'s in it, and press <b>OK</b>. Your seat keeps its own password and email.' },
        { t: 'Sign in again',
          b: 'Your seat restarts by itself, which takes about a minute. Sign in with your <b>seat\'s</b> ' +
             'password. Your library, history and site logins are all there.' },
        // 4.77.3: what the operator's own move ran into, so testers don't have to.
        { t: 'Check your sites',
          b: 'Open <b>Accounts</b> and press <b>Test</b> on each account. A ✓ means it\'s ready. If one says its ' +
             'cookies or login have expired, copy fresh ones into that account\'s <b>🔑 Sign in</b> (each site\'s ' +
             'guide shows how). <b>DeviantArt</b> needs two extra things on a new address: add your seat\'s ' +
             'address to your DeviantArt app (see the DeviantArt guide, step 6), then press <b>Authorise posting</b> ' +
             'again; and to change descriptions, paste a <code>da_cookie</code> (the DeviantArt guide shows how).' },
      ],
      paste: 'Nothing to paste: everything happens in <b>Settings → Moving to another PawPoller</b>, on both PawPollers.',
      renew: { when: 'Nothing to keep alive', how: 'A move is done once. If you change your mind, press <b>Resume this copy</b> on the old PawPoller\'s banner.' },
      notes: [
        'The code never travels: both PawPollers turn it into keys, and everything on the way is locked with them.',
        'Typed a wrong code too many times? The code is cancelled for 15 minutes. Then show a new one.',
        '<b>If sending doesn\'t work</b> (or you\'re moving to a computer, not a seat): on your old PawPoller, choose a moving phrase and press <b>Make moving file</b>. On the new one, under <b>Bring in my old PawPoller</b>, pick the file, type the phrase and press <b>Bring it in</b>. Delete the file afterwards: your library is unencrypted in it (your logins are locked).',
        'Your sign-in doesn\'t move: the new PawPoller keeps its own username, password, email and two-step code.',
        'A link between your desktop app and a server doesn\'t move either. Connect them again afterwards if you use one.',
        'If the new PawPoller already had work in it, its records are replaced by the move\'s. A safety copy is kept first, and artwork is never deleted.',
      ],
    },
    trello: {
      title: 'Trello', kind: 'Commissions board', difficulty: 'Medium',
      summary: 'Your Trello boards inside PawPoller — drag cards here or on your phone, and both stay in step.',
      need: ['A free Trello account', 'A board for your commissions (a new, empty one is fine)'],
      steps: [
        { t: 'Make a board for your commissions',
          b: 'In Trello, make a board with a column for each stage you use. PawPoller has five: ' +
             '<b>Quote</b>, <b>Accepted</b>, <b>In progress</b>, <b>Paid</b> and <b>Delivered</b>. ' +
             'Name the columns whatever you like — you will match them up later, and renaming one ' +
             'afterwards changes nothing.',
          link: { label: 'trello.com', url: 'https://trello.com' } },

        { t: 'Open Trello\'s developer page',
          b: 'Go to <b>trello.com/power-ups/admin</b> and sign in. This is where Trello hands out ' +
             'API keys. It looks like a page for app developers, and it is — but it is also the ' +
             'only way to get a key, so everyone has to come through here.',
          link: { label: 'trello.com/power-ups/admin', url: 'https://trello.com/power-ups/admin' } },

        { t: 'Start a new app',
          b: 'Click <b>New</b>. Trello calls this an "app" or a "Power-Up" — it is the thing ' +
             'Trello issues an API key to, and you have to have one before it will give you a key.' },

        { t: 'Pick "My app doesn\'t use Power-up capabilities"',
          b: 'This is the whole trick, and it is the <b>first thing on the form</b>, above the ' +
             'name box.<br><br>' +
             'Two radio buttons: <b>My app will use Power-up capabilities</b> (selected for you) ' +
             'and <b>My app doesn\'t use Power-up capabilities</b>. Choose the <b>second</b> one. ' +
             'The <b>Iframe connector URL</b> box disappears the moment you do — it only exists ' +
             'for apps that add buttons and panels inside Trello itself, which PawPoller does not. ' +
             'That is why you cannot leave it blank: with the first option chosen, Trello will not ' +
             'let you save without a URL you have no reason to own.<br><br>' +
             '\u26a0 Trello says this <b>cannot be changed after the app is created</b>, so pick it ' +
             'now. If you have already made an app the other way, see the last note at the bottom ' +
             'of this guide — it still works.' },

        { t: 'Fill in the rest and create it',
          b: 'What is left is short:<br><br>' +
             '&bull; <b>App name</b> — anything. "PawPoller" is fine; you can change it later.<br>' +
             '&bull; <b>Workspace</b> — the one your board is in.<br>' +
             '&bull; <b>Email</b> and <b>Support contact</b> — yours.<br>' +
             '&bull; <b>Author</b> — your name.<br><br>' +
             'Press <b>Create</b>.' },

        { t: 'Generate the API key',
          b: 'You land on your app\'s settings. In the list down the left, click ' +
             '<b>Authorization</b>, then <b>Trello Auth</b> underneath it. Press ' +
             '<b>Generate a new Trello Auth API key for this app</b>.<br><br>' +
             'Trello suggests OAuth 2.0 on the same page. Ignore it: that is for apps other ' +
             'people install, and it needs a web address to send them back to. You are setting up ' +
             'your own copy.' },

        { t: 'Three boxes appear \u2014 here is what each one is',
          b: '\u26a0 This page shows <b>three</b> long strings and it is easy to mix them up.<br><br>' +
             '&bull; <b>API key</b> \u2014 the first one. Copy it; it goes in PawPoller\'s ' +
             '<b>API key</b> box.<br>' +
             '&bull; <b>Allowed origins</b> \u2014 leave empty. It only controls where Trello may ' +
             'redirect after an authorisation, and nothing here redirects anywhere.<br>' +
             '&bull; <b>Secret</b> \u2014 the third one. You only need it for <b>live updates</b> ' +
             '(step 12). Trello offers no way to reset it, so treat it like a password you cannot ' +
             'change: paste it into PawPoller and nowhere else.' },

        { t: 'Get the token',
          b: 'Under the API key there is a sentence ending in a <b>Token</b> link \u2014 click it. ' +
             'Trello asks whether to let your app use your account; press <b>Allow</b>. The next ' +
             'page shows one more long string: that is your <b>token</b>. Copy it.<br><br>' +
             'If you would rather not hunt for that link, paste the API key into ' +
             '<b>Settings &rarr; Trello</b> first and press <b>Get my token</b> \u2014 PawPoller ' +
             'opens the same page for you, and asks for slightly fewer permissions while it is ' +
             'there (it does not need access to your profile).<br><br>' +
             '<b>You do not need a callback URL</b>, whichever way you go. The link asks Trello to ' +
             'simply show you the token rather than send it somewhere, so there is nothing to ' +
             'redirect to and nothing to put in <b>Allowed origins</b>. It also asks for a token ' +
             'that <b>never expires</b> \u2014 one with an expiry date would stop the sync on that ' +
             'day with no warning.' },

        { t: 'Paste both into PawPoller',
          b: 'In <b>Settings &rarr; Trello</b>: the <b>API key</b> in the first box, the ' +
             '<b>token</b> in the second.' },

        { t: 'Check it worked',
          b: 'With both boxes filled, press <b>Test</b>. It should answer with your Trello ' +
             'username. If it does not, the two values have most likely ended up in the wrong ' +
             'boxes — the key is the one you generated, the token is the one Trello showed you ' +
             'after you pressed Allow.' },

        { t: 'Save',
          b: 'Press <b>Save</b>. Your boards start arriving by themselves — open ' +
             '<b>Boards</b> in the menu to watch them come in.' },

        { t: 'Optional: copy the Secret, for live updates',
          b: 'Go back to Trello\'s API key page from step 7. The <b>third</b> long string, labelled ' +
             '<b>Secret</b>, is the one you want. Click <b>Show</b> next to it if it is hidden, then ' +
             'copy it.<br><br>' +
             'You only need this if PawPoller runs on a <b>server</b>. It lets Trello tell PawPoller ' +
             'about a change within seconds. The desktop app cannot be reached by Trello, so it checks ' +
             'every minute or so instead, and does not need the Secret.' },

        { t: 'Paste the Secret into PawPoller',
          b: 'In <b>Settings &rarr; Trello</b>, paste it into the <b>Secret</b> box and press ' +
             '<b>Save</b>. Keep it private — do not paste it anywhere else, because Trello ' +
             'offers no way to reset it.' },

        { t: 'Turn on live updates',
          b: 'Still in <b>Settings &rarr; Trello</b>, press <b>Turn on live updates</b>. PawPoller ' +
             'says how many boards it is now watching. If it says Trello could not reach it, nothing ' +
             'is broken — it simply keeps checking on the timer.' },

        { t: 'Optional: pick your commission board',
          b: 'Under <b>Commission board</b>, choose the board from step 1. A row appears for each ' +
             'of its lists; choose which status each list means, or leave it on ' +
             '<b>not a status</b>. Press <b>Save commission board</b>. The Commissions page now ' +
             'shows that board.' },
      ],
      paste: 'Settings → Trello → API key + Token (+ Secret for live updates)',
      renew: {
        when: 'Only if you revoke the token, or chose an expiry date when you approved it',
        how: 'Generate a new token from the same Power-Up page and paste it into ' +
             'Settings → Trello. You can see and revoke what you have approved at ' +
             'trello.com/my/account, under Applications.',
      },
      notes: [
        '<b>It works both ways.</b> Drag a card to another column and the commission follows; ' +
        'change a commission here and the card follows.',
        '<b>If you change the same thing in both places, nothing is overwritten.</b> You are shown ' +
        'both values and which side each came from, and you pick. Until you do, that one field is ' +
        'left alone — everything else keeps syncing.',
        '<b>Nothing is ever deleted.</b> Cards are archived, never deleted. If a card disappears ' +
        'from the board, the commission is kept and simply unlinked. If a lot of cards vanish at ' +
        'once, the sync stops and asks rather than assuming you meant it.',
        '<b>Your attachments stay here.</b> Contracts, reference sheets and WIPs are not uploaded ' +
        'to Trello; the card links back to PawPoller instead.',
        '<b>Prices stay in PawPoller.</b> A card marked as a commission keeps its client, price ' +
        'and notes here; none of it is written onto the card in Trello.',
        '<b>Only one PawPoller can drive a board.</b> If you run both the desktop app and a ' +
        'server, whichever one you set up first keeps the board; the other says so and stays out ' +
        'of the way.',
        '<b>If you already made an app the other way</b>, you do not have to start again. Put any ' +
        'https address you own in the <b>Iframe connector URL</b> box — ' +
        '<code>https://pawpoller.com/</code> will do. Trello only ever fetches that page if ' +
        'the app declares capabilities, and yours declares none, so it is never loaded. Making a ' +
        'fresh app with the right option chosen is tidier, but either works.',
        'A card only becomes a commission when you open it and press <b>Mark as commission</b> ' +
        '\u2014 never on its own.',
      ],
    },
  };

  function _plat(code) {
    try { return (window.platformByCode) ? window.platformByCode(code) : null; }
    catch (e) { return null; }
  }

  function has(code) { return !!GUIDES[code]; }
  function get(code) { return GUIDES[code] || null; }
  function codes() { return Object.keys(GUIDES); }

  function label(code) {
    const p = _plat(code);
    // `title` is for guides with no PLATFORMS entry -- Trello is a commissions
    // board, not a publishing platform, so it has no registry row to take a
    // label from and would otherwise render as "TRELLO".
    return (p && p.label) || (GUIDES[code] && GUIDES[code].title) || code.toUpperCase();
  }
  function emoji(code) {
    const p = _plat(code);
    return (p && p.emoji) || '';
  }
  /* The site's logo where one is bundled (platforms.js sets p.logo), else its emoji —
     the same rule the Platforms page uses. alt="" because the name sits beside it. */
  function icon(code, cls) {
    const p = _plat(code);
    if (p && p.logo) return '<img class="' + cls + '-logo" src="' + p.logo + '" alt="" loading="lazy">';
    return '<span class="' + cls + '-emoji" aria-hidden="true">' + emoji(code) + '</span>';
  }

  /* Ticked steps, saved per guide on this device only (a convenience: a failed read just shows none ticked). */
  function _ticks(code) {
    try { return JSON.parse(localStorage.getItem('pp.guideTicks.' + code) || '[]'); } catch (_) { return []; }
  }
  document.addEventListener('change', (e) => {
    const box = e.target;
    if (!box.classList || !box.classList.contains('guide-step-check')) return;
    const code = box.dataset.guideCode;
    const list = box.closest('.guide-steps');
    const done = [...list.querySelectorAll('.guide-step-check')].filter(c => c.checked).map(c => Number(c.dataset.step));
    try { localStorage.setItem('pp.guideTicks.' + code, JSON.stringify(done)); } catch (_) { /* private mode: ticks just don't persist */ }
    const prog = list.parentElement.querySelector('.guide-progress[data-guide-code="' + code + '"]');
    if (prog) prog.textContent = done.length + ' / ' + list.querySelectorAll('.guide-step-check').length + ' done';
  });

  /* Render the full guide body (used by both the modal and the hub detail). */
  function renderBody(code) {
    const g = GUIDES[code];
    if (!g) return '<p class="muted">No guide for this platform yet.</p>';
    const steps = (g.steps || []).map((s, i) => {
      const link = s.link
        ? ` <a href="${s.link.url}" target="_blank" rel="noopener" class="guide-link">${s.link.label} &#8599;</a>`
        : '';
      const img = s.img && s.img.src
        ? `<a class="guide-fig" href="${s.img.src}" target="_blank" rel="noopener" title="Open full size"><img src="${s.img.src}" alt="${s.img.alt || ''}" loading="lazy"></a>`
        : '';
      return `<li class="guide-step">
          <span class="guide-step-n">${i + 1}</span>
          <div class="guide-step-body"><b>${s.t}</b><div class="guide-step-b">${s.b}${link}</div>${img}</div>
          <input type="checkbox" class="guide-step-check" data-guide-code="${code}" data-step="${i}" aria-label="Step ${i + 1} done"${_ticks(code).includes(i) ? ' checked' : ''}>
        </li>`;
    }).join('');
    const total = (g.steps || []).length;
    const need = (g.need || []).map(n => `<li>${n}</li>`).join('');
    const notes = (g.notes || []).map(n => `<li>${n}</li>`).join('');
    return `
      <p class="guide-summary">${g.summary}</p>
      <div class="guide-badges">
        <span class="guide-badge guide-badge--kind">${g.kind}</span>
        <span class="guide-badge guide-badge--diff">${g.difficulty} setup</span>
      </div>
      <a class="guide-pdf-link" href="/img/guides/${code}/guide.pdf" target="_blank" rel="noopener">
        <span class="guide-pdf-ico" aria-hidden="true">&#128196;</span> Open this guide as a PDF <span aria-hidden="true">&#8599;</span>
      </a>
      <h4 class="guide-h">What you'll need</h4>
      <ul class="guide-need">${need}</ul>
      <h4 class="guide-h">Step by step <span class="guide-progress" data-guide-code="${code}">${_ticks(code).filter(n => n < total).length} / ${total} done</span></h4>
      <ol class="guide-steps">${steps}</ol>
      <h4 class="guide-h">Where it goes in PawPoller</h4>
      <p class="guide-paste">${g.paste}</p>
      <h4 class="guide-h">Keeping it alive</h4>
      <p class="guide-renew"><b>${g.renew.when}.</b> ${g.renew.how}</p>
      ${notes ? `<h4 class="guide-h">Good to know</h4><ul class="guide-notes">${notes}</ul>` : ''}
    `;
  }

  window.PlatformGuides = { has, get, codes, label, emoji, renderBody };

  /* ── Controller: modal, hub page, connect-card triggers ──── */

  function _escClose(e) { if (e.key === 'Escape') closeModal(); }

  function closeModal() {
    const el = document.getElementById('guide-modal');
    if (el) el.remove();
    document.removeEventListener('keydown', _escClose);
  }

  function openModal(code) {
    if (!has(code)) return;
    closeModal();   // never stack two
    const el = document.createElement('div');
    el.className = 'guide-modal';
    el.id = 'guide-modal';
    el.innerHTML =
      '<div class="guide-modal-card" role="dialog" aria-modal="true" aria-label="How to get started: ' + label(code) + '">' +
        '<div class="guide-modal-head">' +
          icon(code, 'guide-modal') +
          '<h3 class="guide-modal-title">How to get started: ' + label(code) + '</h3>' +
          '<button class="guide-modal-close" type="button" aria-label="Close">&times;</button>' +
        '</div>' +
        '<div class="guide-modal-body guide-body">' + renderBody(code) + '</div>' +
      '</div>';
    el.addEventListener('click', e => { if (e.target === el) closeModal(); });
    el.querySelector('.guide-modal-close').addEventListener('click', closeModal);
    document.body.appendChild(el);
    document.addEventListener('keydown', _escClose);
  }

  /* Getting Started hub — one card per platform, click opens the guide. */
  function renderHub() {
    const cards = (window.PLATFORMS || []).map(p => {
      const g = GUIDES[p.code];
      if (!g) return '';
      return '<button class="guide-hub-card" type="button" data-guide="' + p.code + '">' +
        '<div class="guide-hub-card-top">' +
          icon(p.code, 'guide-hub-card') +
          '<span class="guide-hub-card-name">' + p.label + '</span>' +
        '</div>' +
        '<div class="guide-hub-card-kind">' + g.kind + '</div>' +
        '<div class="guide-hub-card-sum">' + g.summary + '</div>' +
        '<div class="guide-hub-card-diff">' + g.difficulty + ' setup &rarr;</div>' +
      '</button>';
    }).join('');
    // Guides that aren't a site (4.77.3): moving to a hosted seat lived only behind a Settings
    // link, so a tester looking in Getting Started never found it.
    const extra = [['move', '📦']].filter(([c]) => GUIDES[c]).map(([c, emoji]) => {
      const g = GUIDES[c];
      return '<button class="guide-hub-card" type="button" data-guide="' + c + '">' +
        '<div class="guide-hub-card-top"><span class="guide-hub-card-emoji" aria-hidden="true">' + emoji + '</span>' +
          '<span class="guide-hub-card-name">' + g.title + '</span></div>' +
        '<div class="guide-hub-card-kind">' + g.kind + '</div>' +
        '<div class="guide-hub-card-sum">' + g.summary + '</div>' +
        '<div class="guide-hub-card-diff">' + g.difficulty + ' &rarr;</div>' +
      '</button>';
    }).join('');
    const html =
      '<div class="guide-hub-head"><h1 class="guide-hub-title">Getting Started</h1></div>' +
      '<p class="guide-hub-intro">Pick a platform to see exactly how to go from nothing to connected — ' +
      'including how to keep it alive when a cookie or token expires.</p>' +
      (extra ? '<h2 class="guide-hub-sub">Moving your PawPoller</h2><div class="guide-hub-grid">' + extra + '</div>' +
               '<h2 class="guide-hub-sub">Your sites</h2>' : '') +
      '<div class="guide-hub-grid">' + cards + '</div>';
    const app = document.getElementById('app');
    if (app) app.innerHTML = html;
  }

  /* Inject a "Setup guide" button next to each platform's connect/disconnect
     button in the Settings → Platforms pane. Idempotent; run after settings
     render. Covers both connected + disconnected states, plus Inkbunny's
     bespoke save button. */
  function injectSettingsButtons() {
    const pane = document.querySelector('.settings-tab-content[data-tab-content="platforms"]');
    if (!pane) return;
    const btns = pane.querySelectorAll('[id$="-connect-btn"], [id$="-disconnect-btn"], #save-creds-btn');
    btns.forEach(btn => {
      let code = btn.id === 'save-creds-btn' ? 'ib'
        : btn.id.replace(/-(connect|disconnect)-btn$/, '');
      if (code === 'telegram' || !has(code)) return;
      const host = btn.parentElement;
      if (!host || host.querySelector('.guide-trigger[data-guide="' + code + '"]')) return;
      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.className = 'guide-trigger';
      trigger.dataset.guide = code;
      trigger.innerHTML = '📖 Setup guide';   // 📖
      btn.insertAdjacentElement('afterend', trigger);
    });
    // 056: one more at the top of each site's own page, connected or not.
    pane.querySelectorAll('details[data-platform]').forEach(d => {
      const code = d.dataset.platform;
      if (!has(code) || d.querySelector('.guide-trigger-top')) return;
      const t = document.createElement('button');
      t.type = 'button';
      t.className = 'guide-trigger guide-trigger-top';
      t.dataset.guide = code;
      t.innerHTML = '📖 Setup guide';
      const summary = d.querySelector(':scope > summary');
      if (summary) summary.insertAdjacentElement('afterend', t); else d.prepend(t);
    });
  }

  /* One delegated click handler powers every [data-guide] trigger (hub cards +
     injected connect-card buttons), so nothing needs re-binding after renders. */
  function _init() {
    if (window.__guidesInit) return;
    window.__guidesInit = true;
    document.addEventListener('click', e => {
      const t = e.target.closest && e.target.closest('[data-guide]');
      if (t && t.dataset.guide) { e.preventDefault(); openModal(t.dataset.guide); }
    });
    // Enter/Space on a role="button" span trigger (e.g. the Platforms-hub
    // "Setup guide" chip, which lives inside an <a> so it isn't a real button).
    document.addEventListener('keydown', e => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const t = e.target.closest && e.target.closest('[data-guide][role="button"]');
      if (t && t.dataset.guide) { e.preventDefault(); openModal(t.dataset.guide); }
    });
  }
  _init();

  window.Guides = { openModal, closeModal, renderHub, injectSettingsButtons, has, codes };
})();
