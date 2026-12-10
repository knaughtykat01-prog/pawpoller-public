/* ── Accounts page (multi-account registry) ──────────────────────
 *
 * Manages multiple accounts per platform. Each platform's *default* account
 * (badge "default") owns the legacy flat credentials and the pre-multi-account
 * history; additional accounts are added here and store their credentials under
 * namespaced keys server-side. Renders into #app and is dispatched from the SPA
 * router on #/accounts.
 */
window.Accounts = {

    _meta: null,   // { platform_names, platform_fields } from the last fetch

    esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
        ));
    },

    async render() {
        const _rt = App._routeToken();   // route race guard (App._stale)
        const app = document.getElementById('app');
        if (App._stale(_rt)) return;
        app.innerHTML = `
            <div class="page-header acct-head"><h1>Accounts</h1>${App._runtimeMode === 'server' ? ''
                : '<button type="button" class="btn btn-secondary btn-sm" data-pb-import="logins">Import from PostyBirb</button>'}${
                (window.SigninHelper && SigninHelper.hasDesktop())
                ? ' <button type="button" class="btn btn-secondary btn-sm" data-signin-helper>Sign in for a server</button>' : ''}</div>
            <p class="acct-intro muted">Run more than one account per platform. Each platform's
            default account keeps your existing credentials; add extra accounts below. Group accounts
            across platforms into a <strong>persona</strong> for scoped views and per-persona digests.</p>${App._runtimeMode === 'server' && !window.pywebview
                ? '<p class="acct-intro muted">To sign in to FurAffinity, X, Newgrounds or Itaku, press <strong>🔑 Sign in</strong> on the account, then <strong>Sign in with the PawPoller app</strong>.</p>' : ''}
            <div class="acct-page">
                <section id="personas-card" class="acct-section">Loading…</section>
                <section id="accounts-add" class="acct-section"></section>
                <div id="accounts-list">Loading…</div>
                <section id="fa-polling-card" class="acct-section"></section>
                <p class="logo-disclaimer">Platform names and logos are trademarks of their respective
                owners, shown only to identify each service. PawPoller is not affiliated with them.</p>
            </div>`;

        // Spec 059: the desktop signs in for a server or seat with that server's one-time code.
        app.querySelector('[data-signin-helper]')?.addEventListener('click', () => SigninHelper.openDesktop());
        this._renderFaPollingToggle(document.getElementById('fa-polling-card'));
        await this._refresh();
    },

    /* Re-fetch accounts + personas and re-fill the data sub-sections IN PLACE.
     * Unlike render() (which rebuilds the whole #app shell and so drops the
     * scroll position back to the top), this leaves the page structure
     * untouched — so calling it after a mutation (assign persona, rename,
     * toggle, delete, add) refreshes the list without the jarring
     * jump-to-top. (2.51.6) */
    async _refresh() {
        const _rt = App._routeToken();   // route race guard (App._stale)
        let data, personas;
        try {
            let prog;
            [data, personas, prog] = await Promise.all([
                API.getAccounts(),
                API.getPersonas().catch(() => ({ personas: [] })),
                (window.Progress && Progress.on()) ? Progress.load().catch(() => null) : null,
            ]);
            // Spec 052 US6: each account's level on the work scale (levels only; accounts give no XP).
            this._levels = {};
            ((prog && prog.accounts) || []).forEach(l => { this._levels[l.subject] = l.level; });
        } catch (err) {
            const list = document.getElementById('accounts-list');
            if (list) list.innerHTML =
                `<section class="acct-section">Failed to load accounts: ${this.esc(err.message)}</section>`;
            return;
        }
        this._meta = data;
        // Browser login is desktop-only; when it is there, the credentials
        // panel offers it PER ACCOUNT (4.6.3) — the platform-level button
        // always wrote the default slot.
        try { this._browserLogin = await API.getBrowserLoginPlatforms(); }
        catch (_) { this._browserLogin = { available: false, platforms: [] }; }
        if (App._stale(_rt)) return;
        this._personas = (personas && personas.personas) || [];
        this._renderPersonasCard(document.getElementById('personas-card'));
        this._renderAddForm(document.getElementById('accounts-add'), data);
        this._renderList(document.getElementById('accounts-list'), data);
    },

    _renderPersonasCard(el) {
        if (!el) return;
        const rows = (this._personas || []).map(p => {
            const n = (p.accounts || []).length;
            return `
            <div class="persona-row">
                <span class="persona-dot" style="background:${this.esc(p.color || 'var(--accent)')}"></span>
                <a class="persona-name" href="#/persona/${p.persona_id}" title="Open persona overview">${this.esc(p.name)}</a>
                <span class="persona-meta">${n} account${n === 1 ? '' : 's'}</span>
                <span class="acct-stats">${this._statChips(p.stats && p.stats.combined)}</span>
                <span class="spacer"></span>
                <span class="acct-actions">
                    <a class="btn btn-sm" href="#/persona/${p.persona_id}">Overview</a>
                    <button class="btn btn-sm" data-persona-rename="${p.persona_id}" data-name="${this.esc(p.name)}">Rename</button>
                    <button class="btn btn-sm btn-danger" data-persona-delete="${p.persona_id}">Delete</button>
                </span>
            </div>`;
        }).join('');
        el.innerHTML = `
            <h3>Personas</h3>
            <p class="acct-section-sub">A persona bundles accounts across platforms into one identity.
            Assign accounts to a persona in the list below.</p>
            ${rows ? `<div class="persona-list">${rows}</div>` : '<p class="muted">No personas yet.</p>'}
            <div class="acct-form" style="margin-top:14px;">
                <label class="acct-field"><span>New persona</span>
                    <input class="acct-input" id="persona-name" type="text" placeholder="e.g. SecondFur"></label>
                <label class="acct-field"><span>Colour</span>
                    <input class="acct-color" id="persona-color" type="color" value="#9a5b34"></label>
                <button id="persona-create-btn" class="btn btn-primary">Create persona</button>
                <span id="persona-msg" class="muted"></span>
            </div>`;
        el.querySelector('#persona-create-btn').addEventListener('click', () => this._createPersona(el));
        el.querySelectorAll('[data-persona-delete]').forEach(btn =>
            btn.addEventListener('click', () => this._deletePersona(btn.dataset.personaDelete)));
        el.querySelectorAll('[data-persona-rename]').forEach(btn =>
            btn.addEventListener('click', () => this._renamePersona(btn.dataset.personaRename, btn.dataset.name)));
    },

    async _createPersona(el) {
        const name = el.querySelector('#persona-name').value.trim();
        const color = el.querySelector('#persona-color').value || '#6c8cff';
        const msg = el.querySelector('#persona-msg');
        if (!name) { msg.textContent = 'Enter a name.'; return; }
        msg.textContent = 'Creating…';
        try {
            await API.createPersona({ name, color });
            this._refresh();
        } catch (err) { msg.textContent = 'Error: ' + err.message; }
    },

    async _renamePersona(id, current) {
        const name = prompt('Rename persona', current || '');
        if (name == null || !name.trim()) return;
        try {
            await API.updatePersona(id, { name: name.trim() });
            this._refresh();
        } catch (err) { alert('Failed to rename: ' + err.message); }
    },

    async _deletePersona(id) {
        if (!confirm('Delete this persona? Its accounts will be unassigned (not deleted).')) return;
        try {
            await API.deletePersona(id);
            this._refresh();
        } catch (err) { alert('Failed to delete persona: ' + err.message); }
    },

    _personaSelect(a) {
        const opts = ['<option value="">Unassigned</option>'].concat(
            (this._personas || []).map(p =>
                `<option value="${p.persona_id}"${a.persona_id === p.persona_id ? ' selected' : ''}>${this.esc(p.name)}</option>`)
        ).join('');
        return `<select class="acct-select sm persona-assign" data-account="${a.account_id}">${opts}</select>`;
    },

    async _assignPersona(accountId, value) {
        try {
            await API.assignAccountPersona(accountId, value === '' ? null : Number(value));
            this._refresh();
        } catch (err) { alert('Failed to assign persona: ' + err.message); }
    },

    async _renderFaPollingToggle(el) {
        if (!el || !window.API) return;
        // Render synchronously (the toggle state fills in after the fetch) so
        // this is never a blank card while preferences load.
        el.innerHTML = `
            <h3>FurAffinity polling</h3>
            <p class="acct-section-sub">FAExport (the proxy PawPoller normally uses for FA stats) is
            blocked by Cloudflare. Enable this to scrape FA directly with your cookies instead.
            <strong>Only works from the desktop app</strong> — FA blocks the datacenter server's IP.</p>
            <label class="acct-setting-row">
                <span class="toggle-switch"><input type="checkbox" id="fa-direct-toggle"><span class="toggle-slider"></span></span>
                <span>Poll FurAffinity directly (bypass FAExport)</span>
            </label>`;
        const cb = el.querySelector('#fa-direct-toggle');
        try {
            const prefs = await API.getPreferences();
            cb.checked = !!prefs.fa_direct_polling;
        } catch (e) { /* default off */ }
        cb.addEventListener('change', async () => {
            try {
                await API.savePreferences({ fa_direct_polling: cb.checked });
            } catch (err) {
                alert('Failed to save: ' + err.message);
                cb.checked = !cb.checked;
            }
        });
    },

    _renderAddForm(el, data) {
        const names = data.platform_names || {};
        const options = Object.keys(names).map(p =>
            `<option value="${p}">${this.esc(names[p])}</option>`).join('');
        el.innerHTML = `
            <h3>Add account</h3>
            <p class="acct-section-sub">Pick a platform, give the account a label, and enter its
            credentials. The first account on a platform becomes its default.</p>
            <div class="acct-form">
                <label class="acct-field"><span>Platform</span>
                    <select class="acct-select" id="acct-platform">${options}</select></label>
                <label class="acct-field"><span>Label</span>
                    <input class="acct-input" id="acct-label" type="text" placeholder="e.g. Alt account"></label>
            </div>
            <div id="acct-cred-fields" class="acct-form" style="margin-top:12px;"></div>
            <div class="acct-form" style="margin-top:14px;">
                <button id="acct-create-btn" class="btn btn-primary">Create account</button>
                <span id="acct-create-msg" class="muted"></span>
            </div>
            ${App._runtimeMode === 'server' ? '' : `<div class="acct-form" style="margin-top:14px;">
                <button id="acct-pb-import" class="btn">Import from PostyBirb</button>
                <span class="muted">Brings over the logins PostyBirb has on this computer. PostyBirb is only read, never changed.</span>
            </div>`}`;
        el.querySelector('#acct-pb-import')?.addEventListener('click', () => App.openPbImport(() => this._refresh(), 'logins'));

        const platformSel = el.querySelector('#acct-platform');
        const renderFields = () => this._renderCredFields(
            el.querySelector('#acct-cred-fields'), platformSel.value, data);
        platformSel.addEventListener('change', renderFields);
        renderFields();

        el.querySelector('#acct-create-btn').addEventListener('click', () => this._create(el));
    },

    _renderCredFields(el, platform, data) {
        const fields = (data.platform_fields || {})[platform] || [];
        // 056: the site's own setup guide, beside the form, when there is one.
        const guide = window.Guides && Guides.has && Guides.has(platform)
            ? `<button type="button" class="guide-trigger" data-guide="${this.esc(platform)}">&#128214; Setup guide</button>` : '';
        el.innerHTML = guide + fields.map(f =>
            `<label class="acct-field"><span>${this.esc(this._prettyField(platform, f.field))}</span>
                <input class="acct-input acct-cred" data-field="${this.esc(f.field)}"
                       type="${f.secret ? 'password' : 'text'}" autocomplete="off"></label>`
        ).join('') || '<span class="muted">No credential fields for this platform.</span>';
    },

    /* Turn a canonical field name into a human label: drop the platform prefix
     * and the underscores (e.g. "tw_auth_token" → "auth token"). */
    _prettyField(platform, field) {
        let f = String(field || '');
        if (f.startsWith(platform + '_')) f = f.slice(platform.length + 1);
        return f.replace(/_/g, ' ');
    },

    async _create(el) {
        const platform = el.querySelector('#acct-platform').value;
        const label = el.querySelector('#acct-label').value.trim();
        const credentials = {};
        el.querySelectorAll('.acct-cred').forEach(inp => {
            if (inp.value) credentials[inp.dataset.field] = inp.value;
        });
        const msg = el.querySelector('#acct-create-msg');
        msg.textContent = 'Creating…';
        try {
            await API.createAccount({ platform, label, credentials });
            msg.textContent = '';
            App.maybePostingDefaults(platform);
            this._refresh();   // re-fill the list in place (keeps scroll position)
        } catch (err) {
            msg.textContent = 'Error: ' + err.message;
        }
    },

    _renderList(el, data) {
        const accounts = data.accounts || [];
        const names = data.platform_names || {};
        if (!accounts.length) {
            el.innerHTML = '<section class="acct-section"><p class="muted">No accounts configured yet.</p></section>';
            return;
        }
        // Group by platform.
        const byPlatform = {};
        accounts.forEach(a => { (byPlatform[a.platform] ||= []).push(a); });

        el.innerHTML = Object.keys(byPlatform).map(platform => {
            const meta = (window.platformByCode && window.platformByCode(platform)) || null;
            const color = meta ? meta.color : 'var(--accent)';
            const emoji = meta ? meta.emoji : '';
            const logo = meta ? meta.logo : '';
            const label = (meta && meta.label) || names[platform] || platform;
            const icon = logo
                ? `<span class="plat-logo"><img src="${logo}" alt="${this.esc(label)} logo" loading="lazy"></span>`
                : (emoji ? `<span class="plat-emoji">${emoji}</span>` : '');
            const list = byPlatform[platform];
            const rows = list.map(a => this._accountRow(a, color)).join('');
            return `<div class="acct-plat-card" style="--pc:${color}">
                        <div class="acct-plat-head">
                            ${icon}
                            <span class="plat-name">${this.esc(label)}</span>
                            <span class="plat-count">${list.length} account${list.length === 1 ? '' : 's'}</span>
                        </div>
                        ${rows}
                    </div>`;
        }).join('');

        // Enabled/disabled is a toggle switch now — listen for change, not click.
        el.querySelectorAll('[data-toggle]').forEach(cb =>
            cb.addEventListener('change', () => this._toggle(cb.dataset.toggle, cb.dataset.enabled === '1')));
        el.querySelectorAll('[data-delete]').forEach(btn =>
            btn.addEventListener('click', () => this._delete(btn.dataset.delete)));
        el.querySelectorAll('[data-rehome]').forEach(btn =>
            btn.addEventListener('click', () => this._showRehome(el, btn.dataset.rehome)));
        el.querySelectorAll('[data-never-post]').forEach(cb =>
            cb.addEventListener('change', async () => {
                try { await API.updateAccount(cb.dataset.neverPost, { never_post: cb.checked }); }
                catch (err) { cb.checked = !cb.checked; window.toast && toast.error('Could not save: ' + err.message); }
            }));
        this._wireDaAuthorise(el);
        this._wirePatreon(el);
        this._wireTrack(el);
        el.querySelectorAll('[data-creds]').forEach(btn =>
            btn.addEventListener('click', () => this._editCredentials(
                btn.dataset.creds, btn.dataset.platform, btn)));
        el.querySelectorAll('[data-test-login]').forEach(btn =>
            btn.addEventListener('click', () => this._testLogin(btn.dataset.testLogin, btn.dataset.platform)));
        el.querySelectorAll('[data-rename]').forEach(btn =>
            btn.addEventListener('click', () => this._renameAccount(btn.dataset.rename, btn.dataset.label)));
        el.querySelectorAll('[data-view-acct]').forEach(btn =>
            btn.addEventListener('click', () => this._viewAccount(btn.dataset.viewAcct, btn.dataset.plat)));
        el.querySelectorAll('.persona-assign').forEach(sel =>
            sel.addEventListener('change', () => this._assignPersona(sel.dataset.account, sel.value)));
    },

    /* FAREHOME: list the pieces, then move them only when the operator says so. */
    async _showRehome(el, id) {
        const box = el.querySelector(`[data-rehome-list="${id}"]`);
        if (!box) return;
        let pieces;
        try { pieces = (await API.faRehomeList(id)).pieces || []; }
        catch (err) { window.toast && toast.error('Could not list them: ' + err.message); return; }
        box.hidden = false;
        if (!pieces.length) { box.textContent = 'Nothing to move now.'; return; }
        box.innerHTML = `<ul class="acct-rehome-list">${pieces.map(p =>
            `<li>${this.esc(p.title || '(untitled)')} <span class="muted">${this.esc(String(p.posted_at || '').slice(0, 10))}</span></li>`).join('')}</ul>
            <button class="btn btn-sm btn-primary" data-rehome-go="${id}">Move ${pieces.length === 1 ? 'it' : `these ${pieces.length}`} to this account</button>
            <button class="btn btn-sm" data-rehome-cancel="${id}">Leave ${pieces.length === 1 ? 'it' : 'them'}</button>`;
        box.querySelector('[data-rehome-cancel]').addEventListener('click', () => { box.hidden = true; box.innerHTML = ''; });
        box.querySelector('[data-rehome-go]').addEventListener('click', async () => {
            try {
                const r = await API.faRehome(id, pieces.map(p => p.submission_id));
                window.toast && toast.success(`Moved ${r.moved} piece${r.moved === 1 ? '' : 's'} to this account.`);
                this._refresh();
            } catch (err) { window.toast && toast.error('Could not move them: ' + err.message); }
        });
    },

    _fmt(n) {
        n = Number(n) || 0;
        if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
        if (n >= 1000) return (n / 1000).toFixed(1) + 'k';
        return String(n);
    },

    /* Per-platform noun for the submissions count — X has "tweets", not "subs". */
    _unit(platform) {
        return {
            tw: 'tweets', bsky: 'posts', mast: 'posts', tum: 'posts', thr: 'posts', ig: 'posts', ik: 'posts', da: 'deviations',
            pix: 'works', ao3: 'works', sqw: 'works', wp: 'stories', e621: 'posts',
            ib: 'submissions', fa: 'submissions', ws: 'submissions', sf: 'submissions',
        }[platform] || 'subs';
    },

    _statsCell(s, platform) {
        if (!s) return '<span class="muted">—</span>';
        return `${this._fmt(s.submissions)} ${this._unit(platform)} · ${this._fmt(s.views)} views · `
             + `${this._fmt(s.favorites)} faves · ${this._fmt(s.comments)} comments`;
    },

    /* Stat chips for the account/persona rows. With platform + accountId, the
     * count chip becomes a link that opens that platform's submissions list
     * scoped to the account — so you can pull up the actual tweets/posts. */
    _statChips(s, platform, accountId, followerCount) {
        if (!s) return '<span class="muted">No data yet</span>';
        const unit = this._unit(platform);
        const count = this._fmt(s.submissions);
        const subs = (platform && accountId)
            ? `<button class="acct-stat acct-stat-link" data-view-acct="${accountId}" data-plat="${this.esc(platform)}" title="View ${unit}"><b>${count}</b> ${unit} →</button>`
            : `<span class="acct-stat"><b>${count}</b> ${unit}</span>`;
        // Follower count only populates for platforms whose poller records one
        // (the 8 in database.followers.FOLLOWER_PLATFORMS); stays 0 → chip hidden
        // for the rest, so this is safe to render unconditionally.
        const followers = (followerCount != null && followerCount > 0)
            ? `<span class="acct-stat"><b>${this._fmt(followerCount)}</b> followers</span>`
            : '';
        return subs
             + `<span class="acct-stat"><b>${this._fmt(s.views)}</b> views</span>`
             + `<span class="acct-stat"><b>${this._fmt(s.favorites)}</b> faves</span>`
             + `<span class="acct-stat"><b>${this._fmt(s.comments)}</b> comments</span>`
             + followers;
    },

    /* Open a platform's submissions list scoped to one account. */
    _viewAccount(accountId, platform) {
        App._accountFilter = App._accountFilter || {};
        App._accountFilter[platform] = Number(accountId);
        window.location.hash = window.platformRoute
            ? window.platformRoute(platform, 'submissions')
            : '#/' + platform;
    },

    _accountRow(a, color) {
        const badge = a.is_default
            ? '<span class="badge badge-default" title="Owns the legacy credentials and history">default</span>' : '';
        const del = a.is_default ? ''
            : `<button class="btn btn-sm btn-danger" data-delete="${a.account_id}">Delete</button>`;
        const toggle = `<label class="toggle-switch" title="${a.enabled ? 'Enabled — click to disable' : 'Disabled — click to enable'}">
                <input type="checkbox" data-toggle="${a.account_id}" data-enabled="${a.enabled ? 1 : 0}" ${a.enabled ? 'checked' : ''}>
                <span class="toggle-slider"></span></label>`;
        // FRIENDGUARD (4.45.4): an account kept here only to be polled — posting, editing
        // and syncing to it are refused everywhere.
        const neverPost = `<label class="acct-never-post" title="PawPoller will never post to, edit or sync this account — for an account that isn't yours">
                <input type="checkbox" data-never-post="${a.account_id}" ${a.never_post ? 'checked' : ''}> Never post</label>`;
        const rename = `<button class="btn btn-sm" data-rename="${a.account_id}" data-label="${this.esc(a.label || '')}">Rename</button>`;
        /* Per-account credential re-entry (3.20.0). Until this existed, the
           only visible place to paste a renewed cookie/token was the main
           per-platform credentials form — which writes the DEFAULT account's
           keys. Renewing a non-default account's expired FA cookies there
           looked like it worked and changed nothing for the account that
           needed it; that is a mistake a real user made, not a hypothetical. */
        // Named "Sign in" (SIGNINVISIBLE, 4.88.1): as "Credentials" nobody found the sign-in
        // buttons inside it. On the four code sites it is the primary button on the card.
        const creds = `<button class="btn btn-sm${['fa', 'tw', 'ng', 'ik', 'th', 'pat'].includes(a.platform) ? ' btn-primary' : ''}"
                       data-creds="${a.account_id}" data-platform="${a.platform}"
                       title="Sign in to THIS account, or paste renewed cookies or tokens">🔑 Sign in</button>`;
        const test = `<button class="btn btn-sm" data-test-login="${a.account_id}" data-platform="${a.platform}"
                      title="Check whether this account's stored login still works">Test</button>
                      <span class="acct-test-status" data-test-status="${a.account_id}"></span>`;
        // DeviantArt posting needs an authorization-code token, which cannot be
        // typed into the credential boxes above because it does not exist until
        // the user approves it in a browser. Every DA account needs its own —
        // the token authorises posting AS that account, so one cannot stand in
        // for another. Status is filled in after render (see _wireDaAuthorise).
        const daAuth = a.platform === 'da'
            ? `<button class="btn btn-sm" data-da-authorise="${a.account_id}"
                       title="DeviantArt must be approved in a browser before this account can post">
                 Authorise posting</button>
               <span class="acct-da-status" data-da-status="${a.account_id}"></span>`
            : '';
        // Spec 028: what an image-board account follows besides its own uploads.
        const track = ['e621', 'fbr', 'r34'].includes(a.platform)
            ? `<button class="btn btn-sm" data-track="${a.account_id}" data-platform="${a.platform}"
                       title="Follow your artist tag and your characters, not just your uploads">Track</button>
               <span class="acct-track-new" data-track-new="${a.account_id}" hidden>New: follow your artist tag and characters</span>`
            : '';
        // Spec 084: Patreon's defaults for new pieces (who sees them, "Tell my members") and Disconnect.
        const pat = a.platform === 'pat'
            ? `<button class="btn btn-sm" data-pat-defaults="${a.account_id}"
                       title="Who sees new pieces on Patreon unless a piece says otherwise">Patreon defaults</button>
               <button class="btn btn-sm" data-pat-disconnect="${a.account_id}"
                       title="Forget this Patreon sign-in, its page and its saved choices">Disconnect</button>
               <div class="acct-pat-defaults" data-pat-box="${a.account_id}" hidden></div>`
            : '';
        // FAREHOME: pieces an earlier FA account with this user name left behind. Listed first, moved only on OK.
        const n = Number(a.fa_rehome) || 0;
        const rehome = n
            ? `<div class="acct-rehome" data-rehome-box="${a.account_id}">
                 <span>${n} piece${n === 1 ? '' : 's'} from an earlier FurAffinity account with this name ${n === 1 ? 'is' : 'are'} stored apart from this one, so ${n === 1 ? "it isn't" : "they aren't"} counted here.</span>
                 <button class="btn btn-sm" data-rehome="${a.account_id}">Show ${n === 1 ? 'it' : 'them'}</button>
                 <div data-rehome-list="${a.account_id}" hidden></div></div>`
            : '';
        return `<div class="acct-card${a.enabled ? '' : ' disabled'}" style="--pc:${color || 'var(--accent)'}">
            <div class="acct-id">
                <span class="acct-name">${this.esc(a.label || '(unnamed)')} ${badge}${(this._levels || {})[`acct:${a.account_id}`]
                    ? `<span class="pg-acct-level" role="img" aria-label="Level ${this._levels[`acct:${a.account_id}`]}">Lv ${this._levels[`acct:${a.account_id}`]}</span>` : ''}</span>
                ${a.handle ? `<span class="acct-handle">${this.esc(a.handle)}</span>` : ''}
            </div>
            <span class="acct-stats">${this._statChips(a.stats, a.platform, a.account_id, a.follower_count)}</span>
            <span class="acct-actions">
                <span class="persona-wrap"><span>Persona</span>${this._personaSelect(a)}</span>
                ${toggle}
                ${neverPost}
                ${rename}
                ${creds}
                ${test}
                ${daAuth}
                ${track}
                ${pat}
                ${del}
                ${rehome}
            </span>
        </div>`;
    },

    /* DeviantArt posting authorisation, per account.
     *
     * Reading a DA account's stats only needs the registered app; posting AS
     * that account needs an authorization-code token that DeviantArt will only
     * issue after a human approves it in a browser. So there is nothing to type
     * into the credential fields, and each account needs its own approval — a
     * token authorises posting as one specific account and cannot stand in for
     * another.
     *
     * Status is fetched per row after render rather than served with the account
     * list, because it is a settings lookup the accounts endpoint does not do
     * and this keeps the two independent. */
    /* ── Per-account credential re-entry (3.20.0) ──
     *
     * Empty fields mean "leave unchanged" — the backend persists only the
     * fields provided — so renewing ONE expired cookie does not force
     * re-typing everything else. Secrets are write-only: nothing prefills. */
    _editCredentials(accountId, platform, btn) {
        const row = btn.closest('.acct-card');
        if (!row) return;
        // The panel used to open with no indication of which account it
        // belonged to — it just appeared under a row, headed "this account".
        // With several accounts on one platform that is a coin flip you cannot
        // check, and a mis-aimed paste looks identical to a working one.
        const acctName = (row.querySelector('.acct-name')?.textContent || '').trim()
            || ('account ' + accountId);
        const existing = row.nextElementSibling;
        if (existing && existing.classList.contains('acct-cred-editor')) {
            existing.remove();                       // toggle closed
            return;
        }
        document.querySelectorAll('.acct-cred-editor').forEach(e => e.remove());

        const fields = ((this._meta || {}).platform_fields || {})[platform] || [];
        const bl = this._browserLogin || {};
        const canBrowser = !!bl.available && (bl.platforms || []).some(p => (p.code || p) === platform);
        // Spec 059: a server or seat signs in through the desktop app with a one-time code.
        const canCode = !bl.available && ['fa', 'tw', 'ng', 'ik', 'th', 'pat'].includes(platform);
        const otherWays = canBrowser || canCode;
        const panel = document.createElement('div');
        panel.className = 'acct-cred-editor acct-form';
        panel.style.cssText = 'margin:6px 0 12px;padding:12px;border:1px solid var(--border);border-radius:8px';
        panel.innerHTML = `
            <p style="font-size:13px;margin:0 0 4px">
                Sign-in for <strong>${this.esc(acctName)}</strong>
                <span class="muted">(#${this.esc(String(accountId))})</span>
            </p>
            ${otherWays ? `<div style="display:flex;gap:8px;margin:8px 0;flex-wrap:wrap">
                ${canBrowser ? `<button class="btn btn-sm btn-primary" data-cred-browser
                    title="Opens the site's own sign-in page; what it keeps is saved to THIS account">Sign in</button>` : ''}
                ${canCode ? `<button class="btn btn-sm btn-primary" data-cred-code>Sign in with the PawPoller app</button>` : ''}
                <button class="btn btn-sm" data-cred-cancel>Cancel</button>
                <span class="acct-cred-msg muted" style="font-size:12px"></span>
            </div>
            <div class="signin-code-panel" data-cred-code-panel></div>
            <details class="other-ways" style="margin-top:8px"><summary style="cursor:pointer;font-size:12px" class="muted">Other ways to connect</summary>` : ''}
            <p class="muted" style="font-size:12px;margin:8px 0 8px">
                Fields left empty keep their current value — paste only what
                changed. For FurAffinity, copy cookies <code>a</code> and
                <code>b</code> from a browser signed in
                <strong>as ${this.esc(acctName)}</strong>: FurAffinity keeps one
                session per browser, so cookies copied while signed in as
                someone else are a valid login for the wrong account.
            </p>
            ${fields.map(f => `
                <label style="display:block;margin-bottom:6px">
                    <span style="font-size:12px">${this.esc(f.field)}</span>
                    <input type="${f.secret ? 'password' : 'text'}" data-cred-field="${this.esc(f.field)}"
                           placeholder="unchanged" autocomplete="off" class="search-input" style="width:100%">
                </label>`).join('')
              || '<span class="muted">No credential fields for this platform.</span>'}
            <div style="display:flex;gap:8px;margin-top:8px">
                <button class="btn btn-sm ${otherWays ? '' : 'btn-primary'}" data-cred-save>Save</button>
                ${otherWays ? '' : `<button class="btn btn-sm" data-cred-cancel>Cancel</button>
                <span class="acct-cred-msg muted" style="font-size:12px"></span>`}
            </div>
            ${otherWays ? '</details>' : ''}`;
        row.after(panel);

        panel.querySelector('[data-cred-cancel]').addEventListener('click', () => panel.remove());
        panel.querySelector('[data-cred-code]')?.addEventListener('click', () => {
            const box = panel.querySelector('[data-cred-code-panel]');
            if (window.SigninHelper) SigninHelper.codePanel(box, { platform, accountId: Number(accountId), onDone: () => this.render() });
        });
        panel.querySelector('[data-cred-browser]')?.addEventListener('click', async (e) => {
            const msg = panel.querySelector('.acct-cred-msg');
            e.target.disabled = true;
            msg.textContent = 'A sign-in window will open — sign in AS this account, then it closes itself.';
            try {
                const r = await API.browserLogin(platform, {}, Number(accountId));
                msg.textContent = r.ok ? 'Saved to this account — press Test to confirm who it is signed in as.'
                                       : (r.message || 'Login cancelled.');
            } catch (err) {
                msg.textContent = 'Error: ' + (err.message || err).replace(/^API \d+:\s*/, '');
            }
            e.target.disabled = false;
        });
        panel.querySelector('[data-cred-save]').addEventListener('click', async () => {
            const credentials = {};
            panel.querySelectorAll('[data-cred-field]').forEach(inp => {
                if (inp.value) credentials[inp.dataset.credField] = inp.value;
            });
            const msg = panel.querySelector('.acct-cred-msg');
            if (!Object.keys(credentials).length) {
                msg.textContent = 'Nothing to save — every field is empty.';
                return;
            }
            msg.textContent = 'Saving…';
            const fields = Object.keys(credentials).join(', ');
            try {
                await API.updateAccount(accountId, { credentials });
                msg.textContent = 'Saved ✓ — testing login…';
                // Prove the paste worked while the person is still looking.
                const t = await API.testAccountLogin(accountId).catch(() => null);

                // On success the panel CLOSES and the row carries the result.
                // Leaving it open with a one-line muted note was read as
                // "nothing happened" — the same three renewals were pasted
                // three times because nothing on screen changed.
                if (t && t.status === 'ok') {
                    this._setTestStatus(accountId, '✓ logged in' +
                        (t.username ? ' as ' + t.username : ''), 'var(--success)');
                    if (window.Sound) Sound.play('connected');
                    this._flashSaved(row, acctName, fields);
                    panel.remove();
                    return;
                }
                // Anything else keeps the panel open — the values are stored,
                // but they do not work yet and re-pasting is the next step.
                if (t && t.status === 'wrong_account') {
                    msg.style.color = 'var(--danger)';
                    msg.textContent = 'Saved, but ' + (t.detail || 'these cookies belong to another account.');
                    this._setTestStatus(accountId,
                        '✗ signed in as ' + (t.username || 'someone else'), 'var(--danger)');
                } else if (t && t.status === 'blocked') {
                    // FA's bot check answered, not FA (4.77.6): the login is untested, not failed.
                    msg.style.color = 'var(--warning)';
                    msg.textContent = "Saved. The login couldn't be checked: " + (t.detail || '');
                    this._setTestStatus(accountId, '⚠ FurAffinity bot check', 'var(--warning)');
                } else if (t && t.status === 'invalid') {
                    msg.style.color = 'var(--danger)';
                    msg.textContent = 'Saved, but the login test FAILED: ' + (t.detail || '');
                    this._setTestStatus(accountId, '✗ login failed', 'var(--danger)');
                } else {
                    // No test for this platform — the save itself is the news.
                    this._flashSaved(row, acctName, fields);
                    panel.remove();
                }
            } catch (err) {
                msg.style.color = 'var(--danger)';
                msg.textContent = 'Save failed: ' + (err.message || err);
            }
        });
    },

    /* Put a result on the account's row, where it survives the panel closing. */
    _setTestStatus(accountId, text, colour) {
        const out = document.querySelector(`[data-test-status="${accountId}"]`);
        if (!out) return;
        out.textContent = text;
        out.style.color = colour || '';
    },

    /* A confirmation that outlives the form it came from.
     *
     * Naming the account and the fields matters more than it looks: the report
     * that prompted this was "I put three lots of new cookies in and it didn't
     * change them over", from someone watching a form that gave no sign it had
     * done anything. Saying "cookies a and b saved for <account>" is the
     * difference between believing it and pasting again. */
    _flashSaved(row, acctName, fields) {
        if (window.toast && window.toast.success) {
            window.toast.success('Saved ' + (fields || 'credentials') + ' for ' + acctName);
        }
        if (!row) return;
        const prev = row.querySelector('.acct-saved-flash');
        if (prev) prev.remove();
        const flash = document.createElement('span');
        flash.className = 'acct-saved-flash';
        flash.textContent = '✓ saved';
        flash.style.cssText = 'color:var(--success);font-size:12px;margin-left:8px';
        (row.querySelector('.acct-name') || row).append(flash);
        setTimeout(() => flash.remove(), 6000);
    },

    /* ── Track (spec 028) ──
     * On e621 and Furbooru most of an artist's work is uploaded by other people with the artist's
     * tag, and art of a writer's characters carries the character's tag. This panel picks what the
     * account follows and whether other people's uploads count in its totals. Rows not yet set up
     * show a "New" nudge until saved. */
    _wireTrack(el) {
        el.querySelectorAll('[data-track]').forEach(async btn => {
            btn.addEventListener('click', () => this._openTrack(btn.dataset.track, btn.dataset.platform, btn));
            try {
                const t = await API.getBoardTrack(btn.dataset.track);
                const nudge = el.querySelector(`[data-track-new="${btn.dataset.track}"]`);
                if (nudge) nudge.hidden = !!t.saved;
            } catch (e) { /* the button still works */ }
        });
    },

    async _openTrack(accountId, platform, btn) {
        const row = btn.closest('.acct-card');
        if (!row) return;
        const existing = row.nextElementSibling;
        if (existing && existing.classList.contains('acct-track-editor')) { existing.remove(); return; }
        document.querySelectorAll('.acct-track-editor').forEach(e => e.remove());
        const site = { e621: 'e621', fbr: 'Furbooru', r34: 'Rule34' }[platform] || platform;
        const panel = document.createElement('div');
        panel.className = 'acct-track-editor acct-form';
        panel.innerHTML = '<p class="muted">Loading…</p>';
        row.after(panel);
        let t;
        try { t = await API.getBoardTrack(accountId); }
        catch (err) { panel.innerHTML = `<p class="muted">Couldn't load: ${this.esc(err.message || err)}</p>`; return; }
        const st = t.settings || {};
        let tags = (st.artist_tags || []).slice();
        let verified = !!st.artist_verified;
        let source = '';
        // First time: suggest the tag (e621's verified link, else the People page) and tick it (FR-009).
        if (!t.saved && !tags.length) {
            try {
                const sug = await API.suggestBoardTag(accountId);
                if (sug.tag) { tags = [sug.tag]; verified = !!sug.verified; source = sug.source; }
            } catch (e) { /* typed instead */ }
        }
        const chars = t.characters || [], untagged = t.characters_untagged || [];
        const tagNote = verified ? 'verified by ' + site : (source === 'people' ? 'from your People page' : '');
        const radio = `tr-count-${accountId}`;
        panel.innerHTML = `
            <p class="acct-track-q"><strong>What should PawPoller follow on ${site}?</strong></p>
            <label class="acct-track-opt"><input type="checkbox" checked disabled> Posts I upload</label>
            <label class="acct-track-opt"><input type="checkbox" data-tr-artist ${tags.length ? 'checked' : ''}>
                Posts with my artist tag</label>
            <div class="acct-track-sub">
                <input type="text" class="search-input" data-tr-tags value="${this.esc(tags.join(', '))}"
                       placeholder="${platform === 'e621' ? 'your_artist_tag' : 'artist:your name'}" autocomplete="off"
                       aria-label="Artist tags, separated by commas">
                <span class="muted" data-tr-tagnote>${this.esc(tagNote)}</span>
            </div>
            <label class="acct-track-opt"><input type="checkbox" data-tr-chars ${st.characters ? 'checked' : ''}
                ${chars.length ? '' : 'disabled'}> Posts of my characters (${chars.length})</label>
            ${chars.length ? `<p class="muted acct-track-sub">${chars.map(c => this.esc(c.name)).join(', ')}</p>` : ''}
            ${untagged.length ? `<p class="muted acct-track-sub">No ${site} tag yet: ${untagged.map(c => this.esc(c.name)).join(', ')}
                · <a href="#/characters">set one on the Characters page</a></p>` : ''}
            ${!chars.length && !untagged.length ? `<p class="muted acct-track-sub">Mark characters as yours on the
                <a href="#/characters">Characters page</a> to follow art of them.</p>` : ''}
            <p class="acct-track-q"><strong>Count posts other people upload in my totals?</strong></p>
            <label class="acct-track-opt"><input type="radio" name="${radio}" value="1" ${st.count_others !== false ? 'checked' : ''}>
                Yes, they're my art</label>
            <label class="acct-track-opt"><input type="radio" name="${radio}" value="0" ${st.count_others === false ? 'checked' : ''}>
                No, show them separately</label>
            <div class="acct-track-actions">
                <button class="btn btn-sm btn-primary" data-tr-save>Save</button>
                <button class="btn btn-sm" data-tr-cancel>Cancel</button>
                <span class="muted" data-tr-status role="status"></span>
            </div>`;
        const $ = sel => panel.querySelector(sel);
        $('[data-tr-tags]').addEventListener('input', () => { verified = false; $('[data-tr-tagnote]').textContent = ''; });
        $('[data-tr-cancel]').addEventListener('click', () => panel.remove());
        $('[data-tr-save]').addEventListener('click', async () => {
            const status = $('[data-tr-status]');
            const list = $('[data-tr-artist]').checked
                ? $('[data-tr-tags]').value.split(',').map(x => x.trim()).filter(Boolean) : [];
            // A typed tag is checked first: one the site doesn't know is refused, and one on far more
            // posts than one artist's work (a common word) asks before pulling all of those in.
            if (!verified) {
                for (const tag of list) {
                    status.textContent = 'Checking ' + tag + '…';
                    try {
                        const c = await API.boardTagCount(accountId, tag);
                        if (c.count == null) { status.textContent = `${site} has no tag "${tag}"`; return; }
                        if (c.count > 5000 && !confirm(`"${tag}" is on ${c.count.toLocaleString()} posts on ${site}. Follow all of them?`)) {
                            status.textContent = ''; return;
                        }
                    } catch (err) { status.textContent = err.message || String(err); return; }
                }
            }
            status.textContent = 'Saving…';
            try {
                const r = await API.saveBoardTrack(accountId, {
                    artist_tags: list, artist_verified: verified, characters: $('[data-tr-chars]').checked,
                    count_others: panel.querySelector(`input[name="${radio}"]:checked`).value === '1',
                });
                const nudge = document.querySelector(`[data-track-new="${accountId}"]`);
                if (nudge) nudge.hidden = true;
                status.textContent = 'Saved. The next check finds them' + (r.moved ? ` (${r.moved} posts moved)` : '') + '.';
            } catch (err) { status.textContent = err.message || String(err); }
        });
    },

    async _testLogin(accountId, platform) {
        const out = document.querySelector(`[data-test-status="${accountId}"]`);
        if (out) out.textContent = '…';
        try {
            const r = await API.testAccountLogin(accountId);
            if (!out) return;
            if (r.status === 'ok') {
                out.textContent = '✓ logged in' + (r.username ? ' as ' + r.username : '');
                out.style.color = 'var(--success)';
                if (window.Sound) Sound.play('connected');
                App.maybePostingDefaults(platform);   // X / Bluesky: ask their post settings once (4.69.0)
            }
            // "Logged in, but as somebody else" is a different problem from
            // "logged in" and from "expired", and only naming it stops the
            // fix being "paste the same cookies again".
            else if (r.status === 'wrong_account') {
                out.textContent = '✗ signed in as ' + (r.username || 'another account');
                out.style.color = 'var(--danger)';
                out.title = r.detail || '';
            }
            // Logged in and able to post, but one job can't run (DA descriptions need the cookie, 4.77.2).
            else if (r.status === 'partial') {
                out.textContent = '⚠ ' + (r.detail || r.code || 'partly working');
                out.style.color = 'var(--warning)';
            }
            else if (r.status === 'blocked') {
                out.textContent = '⚠ FurAffinity bot check';
                out.style.color = 'var(--warning)';
                out.title = r.detail || '';
            }
            else if (r.status === 'invalid') { out.textContent = '✗ ' + (r.detail || 'login expired'); out.style.color = 'var(--danger)'; }
            else { out.textContent = r.detail || r.status; out.style.color = 'var(--text-muted)'; }
        } catch (err) {
            if (out) { out.textContent = '✗ ' + (err.message || err); out.style.color = 'var(--danger)'; }
        }
    },

    /* Patreon (spec 084): per-account defaults through the shared panel, and Disconnect (every pat_* key). */
    _wirePatreon(el) {
        el.querySelectorAll('[data-pat-defaults]').forEach(btn => btn.addEventListener('click', async () => {
            const id = btn.dataset.patDefaults;
            const box = el.querySelector(`[data-pat-box="${id}"]`);
            if (!box || !window.PatreonRows) return;
            if (!box.hidden) { box.hidden = true; return; }
            let saved = {};
            try { saved = (await API.get('/api/pat/auth/status', { account_id: id })).default_audience || {}; } catch (e) { saved = {}; }
            box.innerHTML = window.PatreonRows.html(saved, { kind: 'defaults', rating: 'general' })
                + '<button class="btn btn-sm btn-primary" data-pat-save>Save defaults</button> <span class="acct-pat-msg"></span>';
            box.hidden = false;
            window.PatreonRows.wire(box, id);
            box.querySelector('[data-pat-save]').addEventListener('click', async () => {
                const v = window.PatreonRows.collect(box);
                const msg = box.querySelector('.acct-pat-msg');
                try {
                    await API.patSetDefaultAudience({ account_id: Number(id), audience: v.audience, tier_ids: v.tier_ids || [], notify: v.notify });
                    msg.textContent = 'Saved. Mature pieces still go to paid tiers only.';
                } catch (e) { msg.textContent = e.message || 'Could not save.'; }
            });
        }));
        el.querySelectorAll('[data-pat-disconnect]').forEach(btn => btn.addEventListener('click', async () => {
            if (!confirm('Disconnect this Patreon account? PawPoller forgets its sign-in, page and saved choices. Your posts on Patreon stay.')) return;
            try { await API.patDisconnect(btn.dataset.patDisconnect); btn.textContent = 'Disconnected'; btn.disabled = true; }
            catch (e) { alert(e.message || 'Could not disconnect.'); }
        }));
    },

    _wireDaAuthorise(el) {
        el.querySelectorAll('[data-da-status]').forEach(async span => {
            const id = span.dataset.daStatus;
            try {
                const s = await API.getDAPostingStatus(id);
                if (!s.has_app) {
                    span.textContent = 'no app credentials';
                    span.className = 'acct-da-status muted';
                } else if (s.has_refresh_token) {
                    span.textContent = 'posting authorised';
                    span.className = 'acct-da-status ok';
                } else {
                    span.textContent = 'not authorised';
                    span.className = 'acct-da-status warn';
                }
            } catch {
                span.textContent = '';
            }
        });

        el.querySelectorAll('[data-da-authorise]').forEach(btn =>
            btn.addEventListener('click', async () => {
                const id = btn.dataset.daAuthorise;
                btn.disabled = true;
                try {
                    const info = await API.getDAAuthorizeUrl(id);
                    // Shown every time, not only on failure: DeviantArt's
                    // redirect_uri mismatch appears on ITS page, so by the time
                    // it is wrong the user has already left this one.
                    alert('Approve in the tab that opens. If DeviantArt refuses, this exact '
                        + 'address must be in the app\'s OAuth2 Redirect URI Whitelist: '
                        + info.redirect_uri);
                    window.open(info.url, '_blank', 'noopener');
                } catch (err) {
                    let detail = err.message.replace(/^API \d+:\s*/, '');
                    try { detail = JSON.parse(detail).detail || detail; } catch {}
                    alert('Could not start DeviantArt authorisation: ' + detail);
                } finally {
                    btn.disabled = false;
                }
            }));
    },

    async _renameAccount(id, current) {
        const label = prompt('Account label', current || '');
        if (label == null) return;          // cancelled
        const trimmed = label.trim();
        if (!trimmed) return;               // don't blank the label
        try {
            await API.updateAccount(id, { label: trimmed });
            this._refresh();
        } catch (err) {
            alert('Failed to rename account: ' + err.message);
        }
    },

    /* renderPersonaDetail(id) — the per-persona overview page (#/persona/:id):
     * combined scalar totals + a per-platform breakdown + the member accounts,
     * each linking through to that platform's dashboard scoped to the account. */
    async renderPersonaDetail(id) {
        const _rt = App._routeToken();   // route race guard (App._stale)
        const app = document.getElementById('app');
        if (App._stale(_rt)) return;
        app.innerHTML = `
            <div class="page-header"><h1>Persona</h1></div>
            <div id="persona-detail">Loading…</div>`;
        let resp;
        try {
            resp = await API.getPersona(id);
        } catch (err) {
            if (App._stale(_rt)) return;
            document.getElementById('persona-detail').innerHTML =
                `<div class="card error">Failed to load persona: ${this.esc(err.message)}</div>`;
            return;
        }
        if (App._stale(_rt)) return;
        const p = resp.persona;
        if (!p) {
            document.getElementById('persona-detail').innerHTML =
                '<div class="card muted">Persona not found. <a href="#/accounts">Back to Accounts</a></div>';
            return;
        }
        const names = resp.platform_names || {};
        const combined = (p.stats && p.stats.combined) || {};
        const byPlat = (p.stats && p.stats.by_platform) || {};
        const accts = p.accounts || [];

        const swatch = `<span style="display:inline-block;width:16px;height:16px;border-radius:4px;`
            + `background:${this.esc(p.color || '#6c8cff')};vertical-align:middle;margin-right:.5rem;"></span>`;

        const cards = [
            Components.statCard('Submissions', combined.submissions || 0),
            Components.statCard('Views', combined.views || 0),
            Components.statCard('Favorites', combined.favorites || 0),
            Components.statCard('Comments', combined.comments || 0),
        ].join('');

        const platRows = Object.keys(byPlat).map(plat => {
            const s = byPlat[plat] || {};
            return `<tr>
                <td><strong>${this.esc(names[plat] || plat)}</strong></td>
                <td class="muted">${this._fmt(s.submissions)} subs</td>
                <td class="muted">${this._fmt(s.views)} views</td>
                <td class="muted">${this._fmt(s.favorites)} faves</td>
                <td class="muted">${this._fmt(s.comments)} comments</td>
            </tr>`;
        }).join('');

        const acctRows = accts.map(a => `
            <tr>
                <td><strong>${this.esc(a.label || '(unnamed)')}</strong></td>
                <td class="muted">${this.esc(names[a.platform] || a.platform)}</td>
                <td class="muted">${this.esc(a.handle || '')}</td>
                <td class="muted">${this._statsCell(a.stats, a.platform)}</td>
                <td style="text-align:right;">
                    <button class="btn btn-sm" data-view-acct="${a.account_id}" data-plat="${this.esc(a.platform)}">View →</button>
                </td>
            </tr>`).join('');

        // POSTDEFAULTS: Posting defaults first, where it is found (it sat last, below every account row).
        document.getElementById('persona-detail').innerHTML = `
            <p style="margin:.2rem 0 .8rem;"><a href="#/accounts">← Accounts</a></p>
            <div class="card" style="margin-bottom:1rem;">
                <h2 style="margin:.2rem 0;">${swatch}${this.esc(p.name)}</h2>
                <p class="muted">${accts.length} account(s) across ${Object.keys(byPlat).length} platform(s) with data</p>
            </div>
            <div class="card" id="persona-defaults" style="margin-bottom:1rem;">
                <h3>Posting defaults <span class="muted" style="font-weight:400;font-size:.8rem">— synced, used by ⚡ Quick Publish</span></h3>
                <div style="display:flex;gap:14px;flex-wrap:wrap;align-items:center;margin:.5rem 0;" id="pdef-plats">
                    ${(window.PLATFORMS || []).map(pl => `
                        <label style="font-size:12px;white-space:nowrap;cursor:pointer">
                            <input type="checkbox" class="pdef-plat" value="${this.esc(pl.code)}"
                                ${(p.default_platforms || '').split(',').includes(pl.code) ? 'checked' : ''}>
                            ${pl.emoji || ''} ${this.esc(pl.label)}</label>`).join('')}
                </div>
                <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center;">
                    <label style="font-size:12px">Rating
                        <select id="pdef-rating">
                            <option value="" ${!p.default_rating ? 'selected' : ''}>(no default)</option>
                            ${['general', 'mature', 'adult'].map(r =>
                                `<option value="${r}" ${p.default_rating === r ? 'selected' : ''}>${r}</option>`).join('')}
                        </select></label>
                    <label style="font-size:12px">Preferred posting time
                        <input type="time" id="pdef-time" value="${this.esc(p.preferred_post_time || '')}"></label>
                    <label style="font-size:12px" title="Leave on 'My time zone' unless this persona's audience keeps a different clock">in
                        <select id="pdef-tz" style="width:auto">
                            <option value="">My time zone</option>
                            ${(window.App && App._timezoneOptions ? App._timezoneOptions(p.preferred_post_tz || '') : '')}
                        </select></label>
                    <button class="btn btn-sm btn-primary" id="pdef-save">Save defaults</button>
                    <span id="pdef-msg" class="muted" style="font-size:12px"></span>
                </div>
            </div>
            <div class="stats-grid" style="margin-bottom:1rem;">${cards}</div>
            <div class="card" style="margin-bottom:1rem;">
                <h3>Per-platform breakdown</h3>
                ${platRows ? `<table class="data-table"><tbody>${platRows}</tbody></table>`
                           : '<p class="muted">No platform data polled yet.</p>'}
            </div>
            <div class="card">
                <h3>Accounts in this persona</h3>
                ${acctRows ? `<table class="data-table"><tbody>${acctRows}</tbody></table>`
                           : '<p class="muted">No accounts assigned. Assign some on the <a href="#/accounts">Accounts</a> page.</p>'}
            </div>`;

        // Posting defaults save (gap-wave-3 §1).
        document.getElementById('pdef-save')?.addEventListener('click', async () => {
            const msg = document.getElementById('pdef-msg');
            const plats = Array.from(document.querySelectorAll('.pdef-plat:checked')).map(c => c.value);
            try {
                await API.updatePersona(id, {
                    default_platforms: plats.join(','),
                    default_rating: document.getElementById('pdef-rating')?.value || '',
                    preferred_post_time: document.getElementById('pdef-time')?.value || '',
                    preferred_post_tz: document.getElementById('pdef-tz')?.value || '',
                });
                if (msg) { msg.textContent = 'Saved.'; msg.style.color = 'var(--success)'; }
            } catch (err) {
                if (msg) { msg.textContent = 'Failed: ' + (err.message || err); msg.style.color = 'var(--danger)'; }
            }
        });

        // "View →" opens the platform dashboard pre-scoped to that account.
        document.querySelectorAll('[data-view-acct]').forEach(btn =>
            btn.addEventListener('click', () => {
                const aid = Number(btn.dataset.viewAcct);
                const plat = btn.dataset.plat;
                App._accountFilter = App._accountFilter || {};
                App._accountFilter[plat] = aid;
                window.location.hash = (window.platformRoute ? window.platformRoute(plat) : '#/' + plat);
            }));
    },

    async _toggle(accountId, currentlyEnabled) {
        try {
            await API.updateAccount(accountId, { enabled: !currentlyEnabled });
            this._refresh();
        } catch (err) {
            alert('Failed to update account: ' + err.message);
        }
    },

    async _delete(accountId) {
        if (!confirm('Delete this account? Its credentials will be removed. Polled history is left in place.')) return;
        try {
            await API.deleteAccount(accountId);
            this._refresh();
        } catch (err) {
            alert('Failed to delete account: ' + err.message);
        }
    },
};
