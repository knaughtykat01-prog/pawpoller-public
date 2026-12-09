/* ── Artwork (PostyBirb-style image posting) ─────────────────────
 *
 * The image uploader parallel to the story pages: drop in an image, fill
 * per-platform metadata, publish to multiple art sites at once. Posted art is
 * tracked in the same analytics as stories (pollers auto-discover it).
 * Renders into #app from the SPA router on #/artwork/{new,quick,image,log,ignored}.
 * The bare #/artwork hub was retired in 2.155.0 (it redirects to
 * #/library/type/artwork) and its code was removed in 4.45.5 (backlog L2).
 *
 * Works on both runtimes: the browser file input + FormData upload works
 * everywhere; on the desktop app a native file-dialog bridge
 * (window.pywebview.api.open_image_dialog) lets you pick a local file by path.
 */
window.Artwork = {

    /* Image-capable platforms the hub posts to (v1), shown A–Z by name (SETUPALPHA). */
    _PLATFORMS: window.sortByPlatformName(['ib', 'fa', 'sf', 'bsky', 'tw', 'ik', 'ws', 'da', 'e621', 'fbr', 'ig', 'fn', 'tg', 'pod', 'sc', 'ng', 'yt', 'fb', 'th', 'pat', 'tum', 'thr']),
    /* The announcing platforms — a caption, links to where the piece already
     * lives, hashtags — and therefore the ones whose row carries the per-piece
     * options panel (Telegram since 4.0.10; X and Bluesky since 4.3.7). Mirrors
     * posting/announce.py ANNOUNCERS. */
    // 'discord' (4.41.0, spec 008) is an announcer of OPTIONS only: it has no platform
    // row of its own, just the Discord row _renderPlatformRows adds when a webhook is set.
    _ANNOUNCERS: ['tg', 'tw', 'bsky', 'discord'],
    _PANEL_TITLES: { tg: 'Telegram options', tw: 'X options', bsky: 'Bluesky options', discord: 'Discord options' },
    /* The per-piece text box's cap per platform — the box, not the post: links
     * and hashtags share the real limit, which the poster fits to. */
    _TEXT_CAPS: { tg: 900, tw: 280, bsky: 300 },

    _pendingFile: null,    // browser File awaiting upload
    _pendingPath: null,    // desktop local path awaiting copy
    _previewUrl: null,     // object URL for the live preview (revoked on re-pick)


    esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
        ));
    },

    _plat(code) {
        return (window.PLATFORMS || []).find(p => p.code === code)
            || { code, label: code, emoji: '', color: '#888' };
    },

    _isDesktop() {
        return !!(window.pywebview && window.pywebview.api
            && window.pywebview.api.open_image_dialog);
    },

    _imgUrl(name, file) {
        return `/api/artwork/image?name=${encodeURIComponent(name)}&file=${encodeURIComponent(file)}`;
    },

    _toast(kind, msg) {
        if (window.toast && window.toast[kind]) window.toast[kind](msg);
    },

    /* ── Hub grid — removed in 4.45.5 (backlog L2) ─────────────
     * render() and its hub-only helpers (filter bar, library / discovered /
     * master cards, the masters folding _foldMasters / _masterCard /
     * _splitMaster, and the card import / ignore / delete handlers) had no
     * caller since the hub was retired in 2.155.0. Git history keeps them as
     * the port source should masters folding (backlog L1) ever come back.
     */

    /* ── Create / upload flow ───────────────────────────────── */

    async renderUpload() {
        const _rt = App._routeToken();   // route race guard (App._stale)
        this._pendingFile = null;
        this._pendingPath = null;
        if (this._previewUrl) { URL.revokeObjectURL(this._previewUrl); this._previewUrl = null; }

        const app = document.getElementById('app');
        const desktopBtn = this._isDesktop()
            ? `<button type="button" class="btn" id="art-pick-local">Choose local file…</button>` : '';

        if (App._stale(_rt)) return;
        app.innerHTML = `
            <div class="page-header">
                <h1>New artwork</h1>
                <p class="muted"><a href="#/library/type/artwork">← Back to Library</a>
                    · <a href="#/artwork/quick">⚡ Quick publish</a> for the one-screen version
                    · <a href="#" data-pb-import>Bring in from PostyBirb</a></p>
            </div>
            <div class="artwork-upload">
                <div class="artwork-upload-col">
                    <div id="art-drop" class="artwork-drop">
                        <div class="artwork-drop-inner" id="art-drop-inner">
                            <div class="artwork-drop-icon">&#128444;</div>
                            <p>Drag an image, video or audio file here, or</p>
                            <label class="btn btn-primary">Choose file
                                <input type="file" id="art-file" accept="${window.MediaKinds ? MediaKinds.ACCEPT : 'image/png,image/jpeg,image/gif,image/webp'}" hidden>
                            </label>
                            ${desktopBtn}
                            <p class="muted artwork-drop-hint">${window.MediaKinds ? MediaKinds.HINT : 'PNG, JPG, GIF or WebP'}</p>
                        </div>
                        <img id="art-preview" class="artwork-preview" alt="preview" hidden>
                    </div>
                    <button type="button" id="art-remove" class="btn btn-sm artwork-remove" hidden>&#10005; Remove image</button>
                </div>
                <div class="artwork-upload-col">
                    <div class="card">
                        <label class="field">Title
                            <input type="text" id="art-title" placeholder="Artwork title">
                        </label>
                        <label class="field">Description
                            <textarea id="art-desc" rows="4" placeholder="Caption / description"></textarea>
                        </label>
                        <button type="button" class="btn btn-sm" data-saved-desc="art-desc">📝 Saved description</button>
                        <label class="field">Alt text <span class="muted">(describes the image for screen readers; used on Bluesky)</span>
                            <input type="text" id="art-alt" placeholder="e.g. A grey wolf in a red jacket grins at the viewer">
                        </label>
                        <div class="field-row">
                            <label class="field">Rating
                                <select id="art-rating">
                                    <option value="general">General</option>
                                    <option value="mature">Mature</option>
                                    <option value="adult" selected>Adult</option>
                                </select>
                            </label>
                        </div>
                        <label class="field">Tags <span class="muted">(comma-separated, used as the default for every platform)</span>
                            <textarea id="art-tags" rows="2" placeholder="tag one, tag two, tag three"></textarea>
                        </label>
                        <button type="button" class="btn btn-sm" id="art-tag-browse">🏷️ Browse tag library</button>
                        <button type="button" class="btn btn-sm" data-tag-group="art-tags">➕ Tag group</button>
                    </div>
                    <div class="card">
                        <h3>Publish to</h3>
                        <div id="art-platforms"></div>
                    </div>
                    <div class="artwork-actions">
                        <button class="btn" id="art-save">Save to library</button>
                        <button class="btn btn-primary" id="art-publish">Save &amp; publish</button>
                        <span id="art-msg" class="muted"></span>
                    </div>
                </div>
            </div>`;

        this._renderPlatformRows(document.getElementById('art-platforms'));
        this._wireUpload();
        await this._populateAccountSelectors();
        this._keepTypedAcrossConnect();
    },

    /* 057 US2: a "Connect" detour from Other sites keeps what was typed. Convenience only: this tab, text
       fields only (the picked file can't be kept), and storage may be unavailable. */
    _keepTypedAcrossConnect() {
        const KEY = 'pp.postform.artwork', IDS = ['art-title', 'art-desc', 'art-alt', 'art-tags', 'art-rating'];
        try {
            const saved = JSON.parse(sessionStorage.getItem(KEY) || 'null');
            sessionStorage.removeItem(KEY);
            if (saved) IDS.forEach(id => { const el = document.getElementById(id); if (el && saved[id] != null) el.value = saved[id]; });
        } catch (e) { /* ignore */ }
        document.getElementById('art-platforms')?.addEventListener('click', (e) => {
            if (!e.target.closest('.other-sites-connect')) return;
            const vals = {};
            IDS.forEach(id => { const el = document.getElementById(id); if (el) vals[id] = el.value; });
            try { sessionStorage.setItem(KEY, JSON.stringify(vals)); } catch (err) { /* ignore */ }
        });
    },

    /* Shared platform rows — used by BOTH the artwork form and the
     * Masterpiece publish panel (#mp-detail-platforms), which renders the
     * same classes. Telegram's per-piece options live in the row's own
     * Override section so they appear wherever you pick platforms, rather
     * than only on one screen. */
    _renderPlatformRows(el, optsByCode, extraByCode) {
        // Both maps are keyed by platform code (4.3.7). A caller from before X
        // and Bluesky had panels passed Telegram's alone; that shape still
        // works and is read as {tg: …}.
        const opts = this._byCode(optsByCode);
        const extras = this._byCode(extraByCode);
        // The persona chips render into this host (4.2.0); the rows' slots
        // then carry the resolved account per platform.
        el.innerHTML = '<p class="muted artwork-plat-hint">Tick the sites to post to. A faded site can\'t take this piece: the reason is written under it. Sites under "Other sites" aren\'t connected yet.</p>'
            + '<div class="persona-picker" data-persona-picker hidden></div>' + this._PLATFORMS.map(code => {
            const p = this._plat(code);
            const ann = this._ANNOUNCERS.includes(code);
            const o = opts[code] || {};
            return `
            <div class="artwork-plat-row" data-platform="${code}">
                <label class="artwork-plat-toggle">
                    <input type="checkbox" class="art-plat-check" value="${code}">
                    <span class="artwork-plat-emoji">${p.emoji || ''}</span>
                    <span class="artwork-plat-name">${this.esc(p.label)}</span>
                </label>
                <span class="art-acct-slot" data-platform="${code}"></span>
                <details class="artwork-plat-adv">
                    <summary>${ann
                        ? this._PANEL_TITLES[code] + (Object.values(o).some(v => v) ? ' · set' : '')
                        : 'Override'}</summary>
                    <label class="field">Tags for ${this.esc(p.label)}
                        <input type="text" class="art-plat-tags" data-platform="${code}" placeholder="(defaults to the tags above)">
                    </label>
                    ${ann ? this._tgOptRows(o, { ...(extras[code] || {}), code }) : ''}
                    ${code === 'tum' ? this._tumLabelRows(((extraByCode || {}).tum || {}).tum_label_categories) : ''}
                    ${code === 'th' ? this._thCharRows(((extraByCode || {}).th || {}).character_ids) : ''}
                    ${code === 'pat' && window.PatreonRows ? window.PatreonRows.html((extraByCode || {}).pat || {}, { kind: 'art', ...(((extraByCode || {}).pat || {})._ctx || {}) }) : ''}
                </details>
            </div>`;
        }).join('') + '<div data-discord-slot></div>';
        this._fillDiscordRow(el, opts.discord || {}, extras.discord || {});
        this._wireThChars(el);
        if (window.PatreonRows) window.PatreonRows.wire(el, () => { const s = document.querySelector('.art-acct-select[data-platform="pat"]'); return s && s.value; });   // spec 084
    },

    /* The Discord row (4.41.0, spec 008). Not a platform: a tick for "announce this
     * publish" plus the shared options panel. Only when a webhook is configured, and
     * pre-ticked to match the announce-on-publish switch. Filled after one status
     * fetch, so a page without Discord pays one small request and shows nothing. */
    async _fillDiscordRow(el, opts, extra) {
        const slot = el && el.querySelector('[data-discord-slot]');
        if (!slot) return;
        let st = null;
        try { st = await (await fetch('/api/discord')).json(); } catch (e) { return; }
        if (!st || !st.configured || !slot.isConnected) return;
        const set = Object.values(opts || {}).some(v => v !== undefined && v !== null && v !== '');
        slot.innerHTML = `
            <div class="artwork-plat-row" data-platform="discord" data-announce-only>
                <label class="artwork-plat-toggle">
                    <input type="checkbox" class="art-discord-check"${st.announce_on_publish ? ' checked' : ''}>
                    <span class="artwork-plat-emoji">💬</span>
                    <span class="artwork-plat-name">Announce on Discord</span>
                </label>
                <details class="artwork-plat-adv">
                    <summary>${this._PANEL_TITLES.discord}${set ? ' · set' : ''}</summary>
                    ${this._tgOptRows(opts || {}, { live: (extra || {}).live || [], code: 'discord' })}
                </details>
            </div>`;
    },

    /* This publish's Discord choice: true / false, or undefined when there is no
     * Discord row (then the server follows the announce-on-publish switch). */
    _discordChoice() {
        const cb = document.querySelector('.art-discord-check');
        return cb ? cb.checked : undefined;
    },

    /* Every announcer panel on the page, read back — only explicit choices. The
     * new-artwork page showed these panels but never saved them until 4.41.0. */
    _collectCategories() {
        const out = {};
        this._ANNOUNCERS.forEach(code => {
            if (!document.querySelector(`.art-tg-opt[data-platform="${code}"]`)) return;
            const o = this._collectPlatOpts(code);
            if (Object.keys(o).length) out[code] = o;
        });
        const tl = this._collectTumLabels();          // Tumblr's Mature label ticks (spec 024)
        if (tl) out.tum = { ...(out.tum || {}), tum_label_categories: tl };
        const tc = this._collectThChars();            // Toyhouse characters (spec 062)
        if (tc) out.th = { ...(out.th || {}), character_ids: tc };
        const pat = window.PatreonRows && window.PatreonRows.collect(document);   // Patreon's seven keys (spec 084)
        if (pat) out.pat = pat;
        return out;
    },

    /* A per-platform map, or the pre-4.3.7 Telegram-only value read as {tg}. */
    _byCode(x) {
        if (!x || typeof x !== 'object') return {};
        return this._ANNOUNCERS.some(c => c in x) ? x : { tg: x };
    },

    /* Rows for Components.confirmPublish: one per ticked platform, with the
     * account the row's selector shows (absent when there is one account and
     * therefore no selector). Reads the SAME elements the publish collects
     * from, so the dialog cannot describe a different post than the one sent. */
    _confirmTargets(scope, platforms, accountIds) {
        return (platforms || []).map(code => {
            const p = (window.platformByCode && window.platformByCode(code)) || { label: code, emoji: '' };
            const sel = document.querySelector(`${scope} .art-acct-select[data-platform="${code}"]`);
            const account = sel ? (sel.dataset.accountLabel || ((sel.options && sel.options[sel.selectedIndex]) || {}).text || '') : '';
            // 4.18.0: a site that does not take this media kind is listed as skipped, with its sentence;
            // 4.21.0: the same for a rating above what the site takes.
            const g = (this._gate && this._gate.support && window.MediaKinds)
                ? MediaKinds.acceptance(this._gate.support, code, this._gate.kind, this._gate.ext, this._gate.rating, this._gate.bytes) : { ok: true, reason: '' };
            return { code, label: p.label, emoji: p.emoji, account, disabled: !g.ok, reason: g.reason };
        });
    },

    async _populateAccountSelectors() {
        // 4.2.0: persona-first. Components.personaPicker renders the chips into
        // the host _renderPlatformRows put above the rows and fills each
        // .art-acct-slot with the resolved account (label, dropdown where the
        // persona has two, or "no account" with the row disabled).
        const host = document.querySelector('[data-persona-picker]');
        const scope = host ? host.parentElement : document;
        await Components.personaPicker({
            host: host || document.createElement('div'),
            platforms: this._PLATFORMS,
            slot: code => scope.querySelector(`.art-acct-slot[data-platform="${code}"]`),
            row: code => scope.querySelector(`.artwork-plat-row[data-platform="${code}"]`),
            selectClass: 'art-acct-select',
            storageKey: 'pp-persona-artwork',
        });
    },

    /* The persona the picker inside `scope` is set to (null = All accounts).
     * Sent as persona_id so the server REFUSES, rather than defaults, any
     * platform this persona has no account on (spec §3). */
    _personaId(scope) {
        const h = document.querySelector(`${scope} [data-persona-picker]`);
        return h && h.dataset.personaId ? parseInt(h.dataset.personaId, 10) : null;
    },
    _personaLabel(scope) {
        const h = document.querySelector(`${scope} [data-persona-picker]`);
        return h ? (h.dataset.personaLabel || '') : '';
    },

    /* The "this post only" text boxes the confirm dialog shows: one per
     * announcing platform in the selection (Telegram since 4.3.0; X and
     * Bluesky since 4.3.7). */
    /* The piece's renders for the publish dialog (4.34.0, VARSPLIT).

       The first entry is AUTOMATIC, not "Original", and it is what stays ticked by
       default — because the picker is sent for every piece that has a render, and a
       default of "Original" would silently switch 4.33.0's rating routing off for
       exactly the pieces it exists to serve. Ticking a version adds a submission; it
       never takes the automatic one away.

       `viewKey` (spec 063): the version the piece page is showing. A declared version's key
       ticks that version INSTEAD of Automatic, so Post sends what the person was looking at;
       the original ('') or an undeclared folder picture (null) keeps Automatic. */
    _pubRenders(meta, viewKey) {
        const vs = (meta && meta.variants || []).filter(v => v && v.key && v.image);
        if (!vs.length) return [];
        const viewed = viewKey && vs.some(v => v.key === viewKey) ? viewKey : '';
        return [{ key: '__auto__', checked: !viewed,
                  label: 'Automatic — the fullest version each site allows' },
                { key: '__primary__', label: 'The original',
                  rating: (meta && meta.rating) || '' }]
            .concat(vs.map(v => ({ key: v.key, label: v.label || v.key, rating: v.rating || '',
                                   ...(v.key === viewed ? { checked: true } : {}) })));
    },

    /* The longest enforced gap between posts among the chosen sites, in seconds —
       what the dialog turns into "allow about N minutes". FurAffinity is the outlier
       at 70; it is the reason the warning exists at all. */
    _RENDER_WAIT: { fa: 70, ng: 30, yt: 30, sc: 10, tw: 10 },
    _pubRenderWait(platforms) {
        return (platforms || []).reduce((m, c) => Math.max(m, this._RENDER_WAIT[c] || 5), 0);
    },

    _pubTextBoxes(platforms) {
        return this._ANNOUNCERS.filter(c => (platforms || []).includes(c)).map(code => ({
            code, label: this._plat(code).label, cap: this._TEXT_CAPS[code] || 900,
        }));
    },

    /* The dialog's per-platform text as the publish body's description
     * overrides, or undefined when every box was blank. */
    _pubDescOverrides(conf) {
        const d = (conf && conf.descriptions) || {};
        const out = {};
        Object.keys(d).forEach(code => { if (d[code]) out[code] = d[code]; });
        if (conf && conf.tgDescription && !out.tg) out.tg = conf.tgDescription;
        return Object.keys(out).length ? out : undefined;
    },

    _wireUpload() {
        // 4.21.0: a rating change re-gates the rows (an SFW-only site greys out for adult work).
        const ratingSel = document.getElementById('art-rating');
        if (ratingSel) ratingSel.addEventListener('change', () =>
            this._applyMediaGating('#art-platforms', (this._pendingFile && this._pendingFile.name) || this._pendingPath || '', null, this._pendingFile && this._pendingFile.size));
        const fileInput = document.getElementById('art-file');
        const drop = document.getElementById('art-drop');
        fileInput.addEventListener('change', () => {
            if (fileInput.files && fileInput.files[0]) this._setFile(fileInput.files[0]);
        });
        ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => {
            e.preventDefault(); drop.classList.add('dragover');
        }));
        ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => {
            e.preventDefault(); drop.classList.remove('dragover');
        }));
        drop.addEventListener('drop', e => {
            const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
            if (f) this._setFile(f);
        });

        const localBtn = document.getElementById('art-pick-local');
        if (localBtn) localBtn.addEventListener('click', () => this._pickDesktopFile());

        const removeBtn = document.getElementById('art-remove');
        if (removeBtn) removeBtn.addEventListener('click', () => this._clearFile());

        document.getElementById('art-save').addEventListener('click', () => this._save(false));
        document.getElementById('art-publish').addEventListener('click', () => this._save(true));

        // Tag-library browser — same picker chrome the story editor uses, so
        // artwork tags come from the canonical 4,600-tag database, not free typing.
        const tagBrowseBtn = document.getElementById('art-tag-browse');
        if (tagBrowseBtn) tagBrowseBtn.addEventListener('click', () => this._openTagLibrary());

        // Auto-fill the title from the filename if the user hasn't typed one.
        const titleInput = document.getElementById('art-title');
        titleInput.dataset.touched = '';
        titleInput.addEventListener('input', () => { titleInput.dataset.touched = '1'; });
    },

    async _setFile(file) {
        // 4.18.0 (MEDIATYPES): an image, a video or an audio file. A video / audio file is
        // measured here and gets its poster here — the server never decodes media.
        const kind = window.MediaKinds ? MediaKinds.kindOf(file.name) : (/\.(png|jpe?g|gif|webp)$/i.test(file.name) ? 'image' : null);
        if (!kind) {
            this._toast('error', 'Please choose an image, a video or an audio file (' + (window.MediaKinds ? MediaKinds.HINT : 'PNG, JPG, GIF or WebP') + ').');
            return;
        }
        this._pendingFile = file;
        this._pendingPath = null;
        this._pendingMedia = null;
        this._pendingPoster = null;
        if (this._previewUrl) URL.revokeObjectURL(this._previewUrl);
        this._applyMediaGating('#art-platforms', file.name, null, file.size);
        if (kind === 'image') {
            this._previewUrl = URL.createObjectURL(file);
            this._showPreview(this._previewUrl, file.name);
            return;
        }
        this._showPreview('', file.name);
        const m = await MediaKinds.measure(file, file.name);
        if (this._pendingFile !== file) return;                 // something else was picked meanwhile
        this._pendingMedia = m.media;
        this._pendingPoster = m.poster;
        if (m.posterUrl) { this._previewUrl = m.posterUrl; this._showPreview(m.posterUrl, file.name); }
        const hint = document.querySelector('#art-drop-inner .artwork-drop-hint');
        if (hint) hint.textContent = (MediaKinds.badge(m.media) + ' · ' + file.name) + (m.poster ? '' : ' — no poster could be made; pick one below');
        if (!m.poster) this._toast('error', 'Could not read that ' + kind + ' file to make a poster' + (m.error ? ': ' + m.error : ''));
    },

    /* 4.18.0: a desktop-picked video / audio file was copied by the server with a placeholder
     * poster; fetch it back, measure it here and send the real poster + measurements. */
    async _posterAfterCreate(created) {
        if (!created || !created.poster_pending || !window.MediaKinds) return;
        try {
            const url = MediaKinds.mediaUrl(created.name, created.file);
            const blob = await (await fetch(url, { credentials: 'same-origin' })).blob();
            const file = new File([blob], created.file, { type: blob.type });
            const m = await MediaKinds.measure(file, created.file);
            if (m.poster) await API.setArtworkPoster(created.name, m.poster, m.media);
        } catch (e) {
            this._toast('error', 'Saved, but no poster could be made: ' + (e.message || e));
        }
    },

    /* 4.18.0: grey out the sites that do not take this file's kind, with the site's own sentence. */
    /* 4.21.0: also by rating — an SFW-only site is greyed with the reason (MEDIAPLATS §2). `rating`
     * defaults to the form's own select; the masterpiece page passes the piece's. */
    async _applyMediaGating(scope, filename, rating, bytes) {
        if (!window.MediaKinds) return;
        const kind = MediaKinds.kindOf(filename), ext = MediaKinds.extOf(filename);
        if (rating == null) {
            const sel = document.getElementById('art-rating');
            rating = sel ? sel.value : null;
        }
        this._gate = { kind, ext, rating, bytes: bytes || 0, support: null };
        const rows = () => document.querySelectorAll(`${scope} .artwork-plat-row[data-platform]`);
        const support = await MediaKinds.support();
        if (!this._gate || this._gate.ext !== ext || this._gate.rating !== rating) return;
        this._gate.support = support;
        rows().forEach(r => { const a = MediaKinds.acceptance(support, r.dataset.platform, kind, ext, rating, bytes); this._gateRow(r, a.ok, a.reason); });
    },
    _gateRow(row, ok, reason) {
        row.classList.toggle('is-media-refused', !ok);
        const cb = row.querySelector('.art-plat-check');
        if (cb) {
            // PUBLISHTO (4.92.1): this used to set `disabled = !ok`, which re-enabled a box somebody else had
            // disabled (no account for the persona, a hidden site, already posted). Only undo our own disable.
            if (!ok) {
                cb.checked = false;
                if (!cb.disabled || cb.dataset.personaDisabled) cb.dataset.mediaDisabled = '1';
                cb.disabled = true;
            } else if (cb.dataset.mediaDisabled) {
                delete cb.dataset.mediaDisabled;
                if (!cb.dataset.personaDisabled) cb.disabled = false;
            }
        }
        row.title = ok ? '' : reason;
        // The reason as words under the row: a phone never shows a tooltip.
        let why = row.querySelector('.artwork-plat-why');
        if (!ok && reason) {
            if (!why) { why = document.createElement('p'); why.className = 'artwork-plat-why'; row.appendChild(why); }
            why.textContent = reason;
        } else if (why) why.remove();
    },

    async _pickDesktopFile() {
        try {
            const result = await window.pywebview.api.open_image_dialog();
            const path = Array.isArray(result) ? result[0] : result;
            if (!path) return;
            this._pendingPath = path;
            this._pendingFile = null;
            // Desktop can't object-URL a disk path; show the filename + serve via
            // a transient name? Simplest: show the basename and a generic icon.
            const base = String(path).split(/[\\/]/).pop();
            this._showPreview('', base);
        } catch (e) {
            this._toast('error', 'File dialog failed: ' + (e.message || e));
        }
    },

    _showPreview(url, label) {
        const img = document.getElementById('art-preview');
        const inner = document.getElementById('art-drop-inner');
        const titleInput = document.getElementById('art-title');
        if (titleInput && !titleInput.dataset.touched && !titleInput.value) {
            titleInput.value = (label || '').replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ');
        }
        if (url) {
            img.src = url; img.hidden = false; inner.style.display = 'none';
        } else {
            img.hidden = true; inner.style.display = '';
            inner.querySelector('.artwork-drop-hint').textContent = 'Selected: ' + (label || 'file');
        }
        const removeBtn = document.getElementById('art-remove');
        if (removeBtn) removeBtn.hidden = false;
    },

    /* Clear the chosen image and restore the empty drop zone so a different
     * file can be picked (the upload screen had no way to undo a selection). */
    _clearFile() {
        this._pendingFile = null;
        this._pendingPath = null;
        if (this._previewUrl) { URL.revokeObjectURL(this._previewUrl); this._previewUrl = null; }
        const img = document.getElementById('art-preview');
        const inner = document.getElementById('art-drop-inner');
        const fileInput = document.getElementById('art-file');
        const removeBtn = document.getElementById('art-remove');
        if (img) { img.hidden = true; img.src = ''; }
        if (inner) {
            inner.style.display = '';
            const hint = inner.querySelector('.artwork-drop-hint');
            if (hint) hint.textContent = 'PNG, JPG, GIF or WebP';
        }
        if (fileInput) fileInput.value = '';
        if (removeBtn) removeBtn.hidden = true;
    },

    _parseTags(s) {
        if (!s) return [];
        const sep = s.indexOf(',') >= 0 ? ',' : /\s/;
        return s.split(sep).map(t => t.trim()).filter(Boolean);
    },

    /* Open the shared TagPicker pre-loaded with whatever is already in the
     * default-tags box, and write the confirmed selection straight back. The
     * picker preserves free-typed tags that aren't in the library, so this is
     * lossless — it only ever adds discoverability, never drops a tag. */
    _openTagLibrary(targetId = 'art-tags') {
        if (!window.TagPicker) { this._toast('error', 'Tag library unavailable'); return; }
        const box = document.getElementById(targetId);
        if (!box) return;
        TagPicker.open({
            title: 'Tag library',
            selected: this._parseTags(box.value),
            onConfirm: (names) => { box.value = names.join(', '); },
        });
    },

    _collectMetadata() {
        const title = document.getElementById('art-title').value.trim();
        const description = document.getElementById('art-desc').value;
        const altText = document.getElementById('art-alt')?.value.trim() || '';
        const rating = document.getElementById('art-rating').value;
        const defaultTags = this._parseTags(document.getElementById('art-tags').value);

        const tags = {};
        if (defaultTags.length) tags.default = defaultTags;

        const checked = Array.from(document.querySelectorAll('.art-plat-check:checked')).map(c => c.value);
        // Per-platform tag overrides
        document.querySelectorAll('.art-plat-tags').forEach(inp => {
            const code = inp.dataset.platform;
            if (!checked.includes(code)) return;
            const over = this._parseTags(inp.value);
            if (over.length) tags[code] = over;
        });

        const accountIds = {};
        document.querySelectorAll('.art-acct-select').forEach(sel => {
            if (checked.includes(sel.dataset.platform)) accountIds[sel.dataset.platform] = parseInt(sel.value, 10);
        });

        const categories = this._collectCategories();
        return {
            title, description, rating, tags,
            alt_text: altText,
            platforms: checked,
            ...(Object.keys(categories).length ? { categories } : {}),
            _accountIds: accountIds,
        };
    },

    async _save(publish) {
        const msg = document.getElementById('art-msg');
        const meta = this._collectMetadata();
        if (!this._pendingFile && !this._pendingPath) {
            msg.textContent = 'Choose an image first.'; return;
        }
        if (!meta.title) { msg.textContent = 'Enter a title.'; return; }
        if (publish && !meta.platforms.length) { msg.textContent = 'Tick at least one platform to publish.'; return; }

        const accountIds = meta._accountIds;
        delete meta._accountIds;

        const saveBtn = document.getElementById('art-save');
        const pubBtn = document.getElementById('art-publish');
        saveBtn.disabled = pubBtn.disabled = true;
        msg.textContent = 'Saving…';

        let name;
        if (this._pendingMedia) meta.media = this._pendingMedia;   // 4.18.0: what the browser measured
        try {
            if (this._pendingPath) {
                const r = await API.createArtworkFromPath({ path: this._pendingPath, metadata: meta });
                name = r.name;
                await this._posterAfterCreate(r);
            } else {
                const r = await API.uploadArtwork(this._pendingFile, meta, this._pendingPoster || null,
                    pct => { msg.textContent = `Uploading… ${pct}%`; });
                name = r.name;
            }
        } catch (err) {
            msg.textContent = 'Save failed: ' + err.message;
            saveBtn.disabled = pubBtn.disabled = false;
            return;
        }

        if (!publish) {
            this._toast('success', 'Saved to library');
            window.location.hash = `#/artwork/image/${encodeURIComponent(name)}`;
            return;
        }

        // The piece is saved by now; the dialog decides only whether it goes
        // live. Cancel lands on the saved piece rather than back in the form.
        const conf = await Components.confirmPublish({
            title: meta.title, subtitle: 'New artwork',
            persona: this._personaLabel('#art-platforms'),
            // 055: what each site would refuse or leave out, before the live post.
            targets: await Components.withPublishCheck(
                this._confirmTargets('#art-platforms', meta.platforms, accountIds),
                { artwork_name: name, platforms: meta.platforms, account_ids: accountIds,
                  persona_id: this._personaId('#art-platforms') }),
            textBoxes: this._pubTextBoxes(meta.platforms),
            commentBoxes: window.Comments ? await Comments.boxesFor(meta.platforms) : [],   // spec 021
            journalBox: await Components.journalBox('art'),                                   // spec 027
            renders: this._pubRenders(meta),
            renderWait: this._pubRenderWait(meta.platforms),
        });
        if (!conf) {
            this._toast('info', 'Saved — not published');
            window.location.hash = `#/artwork/image/${encodeURIComponent(name)}`;
            return;
        }
        msg.textContent = 'Publishing…';
        try {
            // spec 017: a background job with the live grid under the message; null = the
            // grid was minimised / the page left, and the activity toast reports instead.
            const send = (extra) => API.publishArtwork({
                artwork_name: name,
                platforms: meta.platforms,
                account_ids: accountIds,
                persona_id: this._personaId('#art-platforms'),
                description_overrides: this._pubDescOverrides(conf),
                comments: conf.comments,          // spec 021: absent = each site's default
                journal: conf.journal,            // spec 027: absent = no journal
                // Each ticked version posts as its own submission (4.34.0). Absent
                // when the piece has no renders, so the ordinary path is unchanged.
                renders: conf.renders,
                discord: this._discordChoice(),   // spec 008: this publish's Discord tick
                confirm_live: true,
                ...extra,
            });
            const res = window.Activity ? await Activity.run(send, msg) : await send({});
            if (!res) return;
            const ok = res.successes || 0;
            const fail = Components.showPublishResults(msg, res.results);
            this._toast(fail ? 'error' : 'success',
                fail ? `${fail} of ${ok + fail} sites failed — see below` : `Published to ${ok} site${ok === 1 ? '' : 's'}`);
            // Stay put on a partial failure: navigating would wipe the panel
            // that says WHICH sites failed. The piece is saved either way.
            if (!fail) window.location.hash = `#/artwork/image/${encodeURIComponent(name)}`;
            else { msg.textContent = 'Some sites failed:'; saveBtn.disabled = pubBtn.disabled = false; }
        } catch (err) {
            msg.textContent = 'Saved, but publish failed: ' + err.message;
            saveBtn.disabled = pubBtn.disabled = false;
        }
    },

    /* ── Detail ─────────────────────────────────────────────── */

    /* UNIFIED ART DETAIL (2.193.0).
     *
     * There used to be two pages for one record: this one (reached from
     * #/artwork/image/{name}) and the Masterpiece detail (#/masterpieces/{name}).
     * They were never two entities — masterpiece.json is a back-compatible
     * SUPERSET of artwork.json, both endpoints load through the same
     * artwork_reader.load_artwork(), and list_masterpieces adopts every artwork
     * folder into the index. There is no discriminator anywhere in the data.
     *
     * The Masterpiece renderer was the superset of the two (variants + per-variant
     * stats, members, pHash linking, sync-to-sites, growth chart, collections,
     * junk, replace-image, fold, prev/next), so it won. The four things only this
     * page had — publish now, schedule, delete, alt text — were ported into it.
     *
     * BOTH routes stay live and render the same page, deliberately: detail_route
     * is authored server-side in submissions_api.py and consumed by the Library,
     * showcase, queue, commissions and Image Tool, so a redirect would have meant
     * repointing all of them for no user-visible gain. */
    async renderDetail(name) {
        if (window.Masterpieces) return window.Masterpieces.renderDetail(name);
        // The pre-2.193 renderer was deleted in 4.5.0; the page IS the Masterpiece page.
        document.getElementById('app').innerHTML = '<div class="card error">The Masterpieces module did not load.</div>';
    },

    /* datetime-local wants 'YYYY-MM-DDTHH:MM' in LOCAL time. Default to one
     * hour out so the picker opens on a sane, in-the-future value. */
    _defaultScheduleLocal() {
        // Persona preferred posting time (gap-wave-3 §1): tomorrow at HH:MM.
        const opt = this._qpState && this._qpState.options
            && this._qpState.options.find(o => o.id === this._qpState.presetId);
        const t = opt && opt.defaults && opt.defaults.time;
        if (t && /^\d{2}:\d{2}$/.test(t)) {
            const tz = opt.defaults.tz;   // the persona's zone (4.50.0); '' = the saved zone
            const local = Utils.time.pickerTomorrowAt(t);
            return tz ? Utils.time.toPicker(Utils.time.toUtc(local, tz)) : local;
        }
        return Utils.time.pickerIn(60);
    },

    /* Telegram per-piece options.
     *
     * Tri-state on purpose: Default / On / Off. A checkbox cannot express
     * "unset", and unset is the common case — it means "whatever the channel is
     * set to". Collapsing that into a bool would silently pin every piece to
     * whatever the default happened to be on the day it was saved. */
    _TG_OPTS: [
        ['spoiler',  'Blur (tap to reveal)',
         'Follows the rating unless set here — an adult piece can go out unblurred, a general one hidden.'],
        ['tags',     'Include hashtags',
         'Off sends the description with no tags appended.'],
        ['caption',  'Include a caption',
         'Off sends the image alone, with no text at all.'],
        ['protect',  'Stop forwarding &amp; saving',
         "Telegram's own anti-repost control — viewers can't forward the post or save the image."],
        ['document', 'Send at full quality',
         'As a file rather than a photo. Telegram re-compresses photos; this keeps the original pixels, but shows as an attachment.'],
        ['silent',   'Post silently',
         'Delivered with no notification ping.'],
        ['pin',      'Pin in the channel',
         'Needs the bot to hold the Pin Messages admin right, which is separate from posting.'],
        ['preview',  'Show link previews',
         'Off suppresses the preview card Telegram generates for the first link in the post.'],
        ['selfcredit', 'Name you as the artist',
         'Off unless set \u2014 a piece you drew carries no \u201cArt by\u201d line. On adds one naming you, linked where your People row has a handle here.'],
    ],

    /* The rows for one announcer's panel. Keys mirror the poster's
     * _resolve_options \u2014 a test holds the two lists to each other. */
    _optsFor(code) {
        return code === 'tw' ? this._TW_OPTS : code === 'bsky' ? this._BSKY_OPTS
            : code === 'discord' ? this._DISCORD_OPTS : this._TG_OPTS;
    },

    /* Discord (4.41.0, spec 008) — posting/discord.py BUILT_INS / resolve_options. */
    _DISCORD_OPTS: [
        ['image',   'Show the image',
         'Sent with the message, so it works for an image that only exists on this machine.'],
        ['spoiler', 'Blur the image',
         'Follows the rating unless set here — adult work is blurred until clicked; Off here is the only way to show it unblurred.'],
        ['silent',  'Post silently',
         'Delivered with no notification ping.'],
        ['caption', 'Include the description', ''],
        ['tags',    'Include hashtags',
         'Off unless set — Discord doesn’t use hashtags.'],
    ],

    /* X (4.3.7) \u2014 posting/platforms/twitter.py _resolve_options. */
    _TW_OPTS: [
        ['sensitive', 'Mark as sensitive',
         'Follows the rating unless set here. X expects the flag on adult media; an unflagged adult image is how an account gets restricted, not how a post gets refused.'],
        ['tags',      'Include hashtags',
         'Dropped first when the post would not fit 280 \u2014 the text always wins.'],
        ['caption',   'Include text',
         'Off sends the image alone.'],
        ['alt',       'Send alt text',
         'Attaches the piece\u2019s alt text to the image. Best-effort: X may refuse it without refusing the post.'],
        ['phototags', 'Tag people in the photo',
         'Off unless set \u2014 tags the people on this piece whose X mention switch is on (People page). A photo tag notifies them. New: not yet proven on live X.'],
        ['selfcredit', 'Name you as the artist',
         'Off unless set \u2014 a piece you drew carries no \u201cArt by\u201d line. On adds one naming you, linked where your People row has a handle here.'],
    ],

    /* Bluesky (4.3.7) \u2014 posting/platforms/bluesky.py _resolve_options. */
    _BSKY_OPTS: [
        ['label',   'Content label',
         'Follows the rating unless set here \u2014 adult pieces get \u201csexual\u201d, mature ones \u201cnudity\u201d.',
         [['none', 'None'], ['nudity', 'Nudity'], ['sexual', 'Sexual'], ['porn', 'Porn'], ['graphic-media', 'Graphic media']]],
        ['tags',    'Include hashtags',
         'Off unless set \u2014 300 graphemes is not much. On, they become clickable tags, and are dropped first when the post would not fit.'],
        ['caption', 'Include text',
         'Off sends the image alone, with its alt text.'],
        ['selfcredit', 'Name you as the artist',
         'Off unless set \u2014 a piece you drew carries no \u201cArt by\u201d line. On adds one naming you, linked where your People row has a handle here.'],
    ],

    /* opts = categories.<code> (the tri-states or choices, plus link_mode /
     * link_platforms). extra = { code, desc, live } is passed only where the
     * page can SAVE what the two 4.3.0 controls collect: `desc` (undefined \u21d2
     * no box) is the stored per-piece text for that platform, `live` the codes
     * this piece is posted to. `code` defaults to 'tg', so a caller from before
     * the panel was shared (4.3.7) still gets Telegram. */
    _tgOptRows(opts, extra) {
        this._wireTgPanelOnce();
        const code = (extra && extra.code) || 'tg';
        const rows = this._optsFor(code).map(([key, label, help, choices]) => {
            const v = (opts || {})[key];
            let select;
            if (!choices) {
                const sel = (v === undefined || v === null) ? '' : (v ? 'on' : 'off');
                select = `<select class="art-tg-opt" data-tgopt="${key}" data-platform="${code}">
                    <option value=""${sel === '' ? ' selected' : ''}>Default</option>
                    <option value="on"${sel === 'on' ? ' selected' : ''}>On</option>
                    <option value="off"${sel === 'off' ? ' selected' : ''}>Off</option>
                </select>`;
            } else {
                // A choice (Bluesky's content label): '' is Default, like the tri-states.
                const cur = (v === undefined || v === null) ? '' : String(v);
                select = `<select class="art-tg-opt" data-tgopt="${key}" data-platform="${code}" data-kind="choice">${
                    [['', 'Default'], ...choices].map(([val, text]) =>
                        `<option value="${val}"${cur === val ? ' selected' : ''}>${this.esc(text)}</option>`).join('')
                }</select>`;
            }
            return `
            <div class="art-tg-row">
                ${select}
                <span class="art-tg-label"><strong>${label}</strong><br><span class="muted">${help}</span></span>
            </div>`;
        }).join('');
        if (!extra) return rows;

        opts = opts || {};
        const p = this._plat(code);
        const uid = Math.random().toString(36).slice(2, 8);
        const desc = extra.desc;
        const cap = this._TEXT_CAPS[code] || 900;
        const descHtml = desc === undefined ? '' : `
            <label class="art-tg-desc-label">
                <span><strong>Text for ${this.esc(p.label)}</strong> <span class="muted">\u2014 optional. Overrides the piece\u2019s description on ${this.esc(p.label)} only; blank uses the announcement blurb, then the description.</span></span>
                <textarea class="art-tg-desc" data-platform="${code}" rows="3" maxlength="${cap}" placeholder="What the ${this.esc(p.label)} post says">${this.esc(desc)}</textarea>
                <span class="art-tg-count muted"></span>
            </label>`;

        // Link picker (spec \u00a78.4, \u00a710 Q3). The stored order comes first so the
        // user's ranking survives a reload; live sites not yet ranked follow.
        // Each panel's list leaves ITSELF out \u2014 a post does not link to itself.
        const mode = ['auto', 'first', 'all', 'pick', 'none'].includes(opts.link_mode) ? opts.link_mode
            : (code === 'discord' ? 'all' : 'auto');   // Discord's card lists every site by default
        const order = Array.isArray(opts.link_platforms) ? opts.link_platforms.map(String) : [];
        const live = (extra.live || []).filter(c => c !== code);
        const listed = [...order, ...live.filter(c => !order.includes(c))];
        const modes = [
            ['auto',  'Automatic', 'links where it is already live; on a fresh piece, wherever it lands first'],
            ['first', 'Wherever it lands first', 'the first site this publish succeeds on'],
            ['all',   'All links', 'every site it is on, in the order below'],
            ['pick',  'Pick\u2026', 'only the ticked sites, in that order'],
            ['none',  'No links', ''],
        ].filter(([v]) => !(code === 'discord' && v === 'auto')).map(([v, l, h]) => `<label title="${this.esc(h)}"><input type="radio" class="art-tg-linkmode" data-platform="${code}" name="tg-linkmode-${uid}" value="${v}"${mode === v ? ' checked' : ''}> ${l}</label>`).join('');
        const list = listed.map(c => {
            const lp = this._plat(c);
            return `<li class="art-tg-link" data-code="${c}">
                <input type="checkbox" class="art-tg-linkpick" data-platform="${code}" value="${c}"${order.includes(c) || mode !== 'pick' ? ' checked' : ''}>
                <span>${lp.emoji || ''} ${this.esc(lp.label)}${live.includes(c) ? '' : ' <span class="muted">(not live)</span>'}</span>
                <button type="button" class="art-tg-linkup" title="Move up \u2014 the first link is the one the post previews">\u25b2</button>
            </li>`;
        }).join('');
        const linksHtml = `
            <div class="art-tg-links">
                <strong>Links in the post</strong>
                <div class="art-tg-links-modes">${modes}</div>
                ${listed.length
                    ? `<ul class="art-tg-linklist"${mode === 'pick' || mode === 'all' ? '' : ' hidden'}>${list}</ul>
                       <span class="muted" style="font-size:11.5px">The first link is the one the post previews.</span>`
                    : code === 'discord'
                    ? `<span class="muted" style="font-size:11.5px">Nothing published yet \u2014 the message links every site this publish lands on.</span>`
                    : `<span class="muted" style="font-size:11.5px">Nothing published yet \u2014 <em>Automatic</em> links wherever this lands first when you publish to several sites at once.</span>`}
            </div>`;
        return rows + descHtml + linksHtml;
    },

    /* Delegated once: the panel is re-rendered by several pages, so wiring it
     * per render would leak listeners. */
    _wireTgPanelOnce() {
        if (this._tgPanelWired) return;
        this._tgPanelWired = true;
        document.addEventListener('change', (e) => {
            const t = e.target;
            if (t && t.classList && t.classList.contains('art-tg-linkmode')) {
                const box = t.closest('.art-tg-links');
                const list = box && box.querySelector('.art-tg-linklist');
                if (list) list.hidden = !(t.value === 'pick' || t.value === 'all');
            }
        });
        document.addEventListener('click', (e) => {
            const up = e.target && e.target.closest && e.target.closest('.art-tg-linkup');
            if (!up) return;
            const li = up.closest('.art-tg-link');
            if (li && li.previousElementSibling) li.parentElement.insertBefore(li, li.previousElementSibling);
        });
        document.addEventListener('input', (e) => {
            const t = e.target;
            if (!(t && t.classList && t.classList.contains('art-tg-desc'))) return;
            const count = t.parentElement && t.parentElement.querySelector('.art-tg-count');
            // The cap is on the WHOLE post (text + hashtags + links), so this is
            // an approximation; the poster measures the real thing and fits.
            const cap = t.maxLength > 0 ? t.maxLength : 900;
            const code = t.dataset.platform || 'tg';
            const note = code === 'tw' ? 'X counts a link as 23 and most emoji as 2; hashtags and links share the 280'
                : code === 'bsky' ? 'Bluesky counts graphemes; hashtags and links share the 300'
                : 'caption limit 1,024 incl. tags and links';
            if (count) count.textContent = `${t.value.length} / ${cap} (${note})`;
        });
    },

    /* Tumblr's Mature label (spec 024, 4.60.0): which content categories a Mature piece is
     * labelled with. Only used when the piece is rated Mature; "Sexual themes" is pre-ticked. */
    _tumLabelRows(saved) {
        const on = Array.isArray(saved) ? saved : ['sexual_themes'];
        const box = (v, l) => `<label style="display:inline-flex;gap:6px;align-items:center;margin-right:14px">
            <input type="checkbox" class="art-tum-label" value="${v}"${on.includes(v) ? ' checked' : ''}> ${l}</label>`;
        return `<div class="field"><span>Tumblr's Mature label (only for Mature pieces)</span>
            <div>${box('sexual_themes', 'Sexual themes')}${box('violence', 'Violence')}${box('drug_use', 'Drug and alcohol use')}</div>
            <small style="color:var(--text-muted)">A Mature piece goes up as a draft with this label and is published once Tumblr shows the label on it.</small></div>`;
    },
    /* Toyhouse's character picker (spec 062). The list is read from Toyhouse only when the row's
     * Override is opened, so opening the post form never touches the site. */
    _thCharRows(saved) {
        const ids = Array.isArray(saved) ? saved.map(String) : [];
        return `<div class="field art-th-chars" data-saved="${this.esc(JSON.stringify(ids))}">
            <span>Toyhouse characters (pick at least one; the image is added to each one's gallery)</span>
            <div class="art-th-list" style="color:var(--text-muted);font-size:13px">${ids.length ? ids.length + ' picked. ' : ''}Loading when opened…</div></div>`;
    },
    _wireThChars(el) {
        const box = el && el.querySelector('.art-th-chars');
        const det = box && box.closest('details');
        if (!det) return;
        det.addEventListener('toggle', async () => {
            if (!det.open || box.dataset.loaded) return;
            box.dataset.loaded = '1';
            const list = box.querySelector('.art-th-list');
            let saved = [];
            try { saved = JSON.parse(box.dataset.saved || '[]'); } catch (e) { saved = []; }
            const sel = document.querySelector('.art-acct-select[data-platform="th"]');
            try {
                const r = await API.getTHCharacters(sel && sel.value ? { account_id: sel.value } : undefined);
                // Picked ones first; a search box + scrolling list, since an account can hold hundreds.
                const chars = (r.characters || []).slice().sort((a, b) =>
                    (saved.includes(String(b.id)) ? 1 : 0) - (saved.includes(String(a.id)) ? 1 : 0));
                if (!chars.length) {
                    list.textContent = 'No characters on this Toyhouse account yet. Make one on Toyhouse first.';
                } else {
                    list.style.color = '';
                    list.innerHTML = `<input type="text" class="art-th-search" placeholder="Search ${chars.length} characters…" aria-label="Search Toyhouse characters" style="width:100%;margin-bottom:6px">
                        <div class="art-th-count" style="color:var(--text-muted);margin-bottom:4px"></div>
                        <div class="art-th-scroll" style="max-height:260px;overflow-y:auto;border:1px solid var(--border);border-radius:6px;padding:4px 8px">
                        ${chars.map(c => `<label style="display:flex;gap:8px;align-items:center;padding:5px 0;text-align:left">
                            <input type="checkbox" class="art-th-char" style="flex:none;width:auto;margin:0" value="${this.esc(String(c.id))}"${saved.includes(String(c.id)) ? ' checked' : ''}>
                            <span style="flex:1;min-width:0;overflow-wrap:anywhere">${this.esc(c.name)}</span></label>`).join('')}
                        <div class="art-th-none" hidden style="color:var(--text-muted);padding:5px 0">No character matches.</div></div>`;
                    const count = list.querySelector('.art-th-count');
                    const recount = () => {
                        const n = list.querySelectorAll('.art-th-char:checked').length;
                        count.textContent = n ? `${n} picked` : 'None picked yet';
                    };
                    recount();
                    list.addEventListener('change', recount);
                    list.querySelector('.art-th-search').addEventListener('input', (ev) => {
                        const q = ev.target.value.trim().toLowerCase();
                        let shown = 0;
                        list.querySelectorAll('.art-th-scroll label').forEach(l => {
                            const hit = !q || l.textContent.toLowerCase().includes(q);
                            l.style.display = hit ? 'flex' : 'none';
                            if (hit) shown++;
                        });
                        list.querySelector('.art-th-none').hidden = shown > 0;
                    });
                }
                box.dataset.ready = '1';
            } catch (e) {
                delete box.dataset.loaded;
                list.textContent = 'Could not load your Toyhouse characters. Close and open this again to retry.';
            }
        });
    },
    _collectThChars() {
        const box = document.querySelector('.art-th-chars');
        if (!box || !box.dataset.ready) return null;
        return Array.from(box.querySelectorAll('.art-th-char')).filter(b => b.checked).map(b => b.value);
    },
    _collectTumLabels() {
        const boxes = document.querySelectorAll('.art-tum-label');
        if (!boxes.length) return null;
        return Array.from(boxes).filter(b => b.checked).map(b => b.value);
    },

    /* The stored per-piece text for one announcer, or null when the page
     * shows no box for it. */
    _collectPlatDesc(code) {
        const el = document.querySelector(`.art-tg-desc[data-platform="${code}"]`);
        return el ? el.value.trim() : null;
    },
    /* _collectTgDesc / _collectTgOpts were deleted in 4.34.4 — hardcoded 'tg'
       wrappers left behind when the announcer panels went per-platform; every
       caller passes a code to _collectPlatDesc / _collectPlatOpts directly. */

    /* One announcer's panel, read back. Only EXPLICIT choices are stored. */
    _collectPlatOpts(code) {
        const out = {};
        document.querySelectorAll(`.art-tg-opt[data-platform="${code}"]`).forEach(sel => {
            if (sel.value === 'on') out[sel.dataset.tgopt] = true;
            else if (sel.value === 'off') out[sel.dataset.tgopt] = false;
            // A choice control stores its value; '' (Default) stays absent, so an
            // untouched option keeps following the rating / platform default.
            else if (sel.dataset.kind === 'choice' && sel.value) out[sel.dataset.tgopt] = sel.value;
        });
        // Link picker (4.3.0). NOT booleans \u2014 the poster reads these two raw.
        // The default ('auto'; Discord's is 'all') is stored as absence, like the tri-states.
        const dflt = code === 'discord' ? 'all' : 'auto';
        const modeEl = document.querySelector(`.art-tg-linkmode[data-platform="${code}"]:checked`);
        if (modeEl && modeEl.value && modeEl.value !== dflt) out.link_mode = modeEl.value;
        const picks = Array.from(document.querySelectorAll(`.art-tg-linkpick[data-platform="${code}"]:checked`)).map(c => c.value);
        // Discord's untouched 'all' saves nothing, so a piece isn't pinned to today's sites.
        const keepOrder = modeEl && (modeEl.value === 'pick' || (modeEl.value === 'all' && code !== 'discord'));
        if (picks.length && (!modeEl || keepOrder)) out.link_platforms = picks;
        return out;
    },

    async _delete(name) {
        if (!confirm('Delete this artwork from your library? Any already-published posts stay live on each platform.')) return;
        try {
            await API.deleteArtwork(name);
            this._toast('success', 'Deleted');
            window.location.hash = '#/library/type/artwork';
        } catch (err) {
            this._toast('error', 'Delete failed: ' + err.message);
        }
    },

    /* ── Log ────────────────────────────────────────────────── */

    async renderLog() {
        const _rt = App._routeToken();   // route race guard (App._stale)
        const app = document.getElementById('app');
        if (App._stale(_rt)) return;
        app.innerHTML = `
            <div class="page-header">
                <h1>Artwork history</h1>
                <p class="muted"><a href="#/library/type/artwork">← Back to Library</a></p>
            </div>
            <div id="art-log"><div class="loading-spinner">Loading…</div></div>`;
        let data;
        try {
            data = await API.getArtworkLog();
        } catch (err) {
            if (App._stale(_rt)) return;
            document.getElementById('art-log').innerHTML =
                `<div class="card error">Failed to load: ${this.esc(err.message)}</div>`;
            return;
        }
        if (App._stale(_rt)) return;
        const rows = (data.log || []).map(e => `
            <tr>
                <td>${this.esc(e.created_at || '')}</td>
                <td>${this._plat(e.platform).emoji || ''} ${this.esc(this._plat(e.platform).label)}</td>
                <td>${this.esc(e.story_name || '')}</td>
                <td>${this.esc(e.action || '')}</td>
                <td><span class="artwork-status artwork-status--${this.esc(e.status)}">${this.esc(e.status)}</span></td>
                <td class="muted">${this.esc(e.error_message || '')}</td>
            </tr>`).join('');
        document.getElementById('art-log').innerHTML = rows
            ? `<table class="data-table"><thead><tr><th>When</th><th>Platform</th><th>Artwork</th><th>Action</th><th>Status</th><th>Error</th></tr></thead><tbody>${rows}</tbody></table>`
            : '<div class="empty-state"><p class="muted">No artwork posts yet.</p></div>';
    },

    /* Manage the Ignore list — the discovered tiles the user hid from the hub.
     * Each row can be restored (un-ignored), which brings it back to the hub on
     * the next load. Keeps Ignore from being a one-way trap. */
    async renderIgnored() {
        const _rt = App._routeToken();   // route race guard (App._stale)
        const app = document.getElementById('app');
        if (App._stale(_rt)) return;
        app.innerHTML = `
            <div class="page-header">
                <h1>Ignored artwork</h1>
                <p class="muted"><a href="#/library/type/artwork">← Back to Library</a> · Hidden discovered tiles. Restore any to
                bring it back to the hub.</p>
            </div>
            <div id="art-ignored"><div class="loading-spinner">Loading…</div></div>`;
        const wrap = document.getElementById('art-ignored');
        let data;
        try {
            data = await API.getIgnoredDiscovered();
        } catch (err) {
            wrap.innerHTML = `<div class="card error">Failed to load: ${this.esc(err.message)}</div>`;
            return;
        }
        const items = data.ignored || [];
        if (!items.length) {
            wrap.innerHTML = '<div class="empty-state"><p class="muted">Nothing ignored. '
                + 'Use 🚫 Ignore on a discovered tile to hide art you don\'t want here.</p></div>';
            return;
        }
        const rows = items.map(e => `
            <tr>
                <td>${this._plat(e.platform).emoji || ''} ${this.esc(this._plat(e.platform).label)}</td>
                <td class="muted">#${this.esc(e.submission_id)}</td>
                <td class="muted">${this.esc(e.ignored_at || '')}</td>
                <td><button class="btn btn-sm art-unignore-btn"
                    data-platform="${this.esc(e.platform)}" data-sid="${this.esc(e.submission_id)}">↩ Restore</button></td>
            </tr>`).join('');
        wrap.innerHTML = `<table class="data-table"><thead><tr><th>Platform</th><th>Submission</th>`
            + `<th>Ignored</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
        wrap.addEventListener('click', async e => {
            const btn = e.target.closest('.art-unignore-btn');
            if (!btn) return;
            btn.disabled = true;
            try {
                await API.unignoreDiscovered(btn.dataset.platform, btn.dataset.sid);
                const tr = btn.closest('tr');
                if (tr) tr.remove();
                this._toast('success', 'Restored to the hub');
                if (!wrap.querySelector('tbody tr')) this.renderIgnored();
            } catch (err) {
                btn.disabled = false;
                this._toast('error', 'Restore failed: ' + err.message);
            }
        });
    },

    /* ── Quick Publish (#/artwork/quick) ─────────────────────────
     * The 80% case on one screen: drop an image, pick a persona, publish.
     * A persona IS the preset — its accounts define which art sites to post to
     * and as which account. Rating + tags (and any platforms you switch off) are
     * remembered per persona in localStorage, so the second time you pick a
     * persona it comes back configured. Reuses the same upload + publish
     * endpoints as the full form; the full form (#/artwork/new) stays the escape
     * hatch for per-platform overrides.
     */

    _qpState: null,   // { map: {presetId: {platform: account_id}}, personas, presetId }

    _qpPresetKey(id) { return 'pp-quickpub-preset:' + id; },

    _qpLoadPreset(id) {
        try { return JSON.parse(localStorage.getItem(this._qpPresetKey(id))) || {}; }
        catch (e) { return {}; }
    },
    _qpSavePreset(id, data) {
        try { localStorage.setItem(this._qpPresetKey(id), JSON.stringify(data)); } catch (e) { /* quota */ }
    },

    /* Group enabled art accounts into per-persona presets + an "All accounts"
     * catch-all. Each preset maps a platform → the account to post as (the
     * persona's default account on that platform, else its first). */
    _qpBuildMap(accounts) {
        // 057: a site switched off in Settings isn't offered here either; a Never-post account never is.
        const hidden = new Set(window.HIDDEN_PLATFORMS || []);
        const artset = new Set(this._PLATFORMS.filter(c => !hidden.has(c)));
        const enabled = (accounts || []).filter(a => a.enabled && !a.never_post && artset.has(a.platform));
        const per = {};        // presetId -> {platform: account_id}
        const all = {};
        const multi = {};      // presetId -> {platform: [accounts]} where 2+ exist (4.2.0)
        const multiAll = {};
        const names = {};      // account_id -> label, for the confirm dialog
        const put = (bag, a) => {
            if (!(a.platform in bag) || a.is_default) bag[a.platform] = a.account_id;
        };
        const note = (bag, a) => { (bag[a.platform] = bag[a.platform] || []).push(a); };
        for (const a of enabled) {
            names[a.account_id] = a.label || a.handle || ('account ' + a.account_id);
            const pid = a.persona_id ? ('p' + a.persona_id) : null;
            if (pid) { (per[pid] = per[pid] || {}); put(per[pid], a); note(multi[pid] = multi[pid] || {}, a); }
            put(all, a); note(multiAll, a);
        }
        // Keep only the platforms where the choice is real. Before 4.2.0 `put`
        // kept the default (or first) and the other account was unreachable,
        // with no sign a choice had been made — spec §2.
        const prune = (m) => { for (const c of Object.keys(m)) if (m[c].length < 2) delete m[c]; };
        Object.values(multi).forEach(prune);
        prune(multiAll);
        return { per, all, multi, multiAll, names };
    },

    /* A dropdown beside a platform chip where the preset holds 2+ accounts there. */
    _qpAcctSelect(opt, code) {
        const accts = (opt.multi || {})[code];
        if (!accts || accts.length < 2) return '';
        const opts = accts.map(a =>
            `<option value="${a.account_id}"${a.account_id === opt.map[code] ? ' selected' : ''}>` +
            `${this.esc(a.label || a.handle || ('account ' + a.account_id))}</option>`).join('');
        return `<label class="acct-as acct-as--choice" title="${this.esc(opt.label)} has ${accts.length} accounts here — pick one">` +
            `as <select class="qp-acct" data-plat="${code}">${opts}</select>` +
            `<span class="acct-choice-mark">${accts.length} accounts</span></label>`;
    },

    _qpAccountId(opt, code) {
        const sel = document.querySelector(`#qp-platforms .qp-acct[data-plat="${code}"]`);
        return sel ? parseInt(sel.value, 10) : opt.map[code];
    },

    _qpPersonaId(opt) {
        return opt && opt.id && opt.id !== 'all' ? parseInt(String(opt.id).slice(1), 10) : null;
    },

    async renderQuick() {
        const _rt = App._routeToken();   // route race guard (App._stale)
        const app = document.getElementById('app');
        if (App._stale(_rt)) return;
        app.innerHTML = `
            <div class="page-header">
                <h1>⚡ Quick publish</h1>
                <p class="muted">Drop an image, pick who's posting, go. Need per-site tweaks?
                    <a href="#/artwork/new">Use the full form</a>.</p>
            </div>
            <div class="qp-wrap" style="max-width:640px;display:flex;flex-direction:column;gap:1rem;">
                <div class="card">
                    <div id="qp-drop" class="artwork-drop" tabindex="0">
                        <img id="qp-preview" alt="" hidden style="max-width:100%;max-height:340px;border-radius:8px;">
                        <div id="qp-drop-inner" class="artwork-drop-inner">
                            <div class="artwork-drop-ico">🖼️</div>
                            <div>Drop an image here or <label for="qp-file" style="text-decoration:underline;cursor:pointer;color:var(--accent);">choose a file</label>
                                ${this._isDesktop() ? '· <button type="button" class="btn btn-sm" id="qp-pick-local">Pick from computer</button>' : ''}</div>
                            <div class="artwork-drop-hint muted">${window.MediaKinds ? MediaKinds.HINT : 'PNG, JPG, GIF or WebP'}</div>
                        </div>
                        <input type="file" id="qp-file" accept="${window.MediaKinds ? MediaKinds.ACCEPT : 'image/png,image/jpeg,image/gif,image/webp'}" hidden>
                    </div>
                    <button type="button" class="btn btn-sm" id="qp-remove" hidden style="margin-top:.5rem;">Remove image</button>
                    <label class="field" style="margin-top:.6rem;">Title
                        <input type="text" id="qp-title" placeholder="(defaults to the file name)">
                    </label>
                </div>

                <div class="card">
                    <h3 style="margin-top:0;">Publish as</h3>
                    <div id="qp-personas" class="qp-personas" style="display:flex;flex-wrap:wrap;gap:.4rem;"></div>
                    <div style="margin-top:.7rem;">
                        <div class="muted" style="font-size:.85rem;margin-bottom:.3rem;">Going to (tap to toggle):</div>
                        <div id="qp-platforms" class="qp-platforms" style="display:flex;flex-wrap:wrap;gap:.4rem;"></div>
                        <p id="qp-usual" class="muted" style="font-size:.8rem;margin:.35rem 0 0;" hidden></p>
                    </div>
                    <div class="field-row" style="margin-top:.7rem;display:flex;gap:.8rem;flex-wrap:wrap;">
                        <label class="field" style="flex:0 0 auto;">Rating
                            <select id="qp-rating">
                                <option value="general">General</option>
                                <option value="mature">Mature</option>
                                <option value="adult" selected>Adult</option>
                            </select>
                        </label>
                        <label class="field" style="flex:1 1 200px;">Tags <span class="muted">(comma-separated)</span>
                            <textarea id="qp-tags" rows="2" placeholder="tag one, tag two"></textarea>
                        </label>
                    </div>
                    <button type="button" class="btn btn-sm" id="qp-tag-browse">🏷️ Browse tag library</button>
                </div>

                <div style="display:flex;align-items:center;gap:.8rem;">
                    <button class="btn btn-primary" id="qp-go" style="padding:.6rem 1.4rem;font-size:1.02rem;">Publish now</button>
                    <button class="btn btn-outline" id="qp-schedule">🕐 Schedule…</button>
                    <span id="qp-msg" class="muted"></span>
                </div>
                <div class="schedule-form" id="qp-schedule-form" style="display:none">
                    <div class="schedule-form-inner">
                        <label class="schedule-label" for="qp-schedule-dt">Publish at:</label>
                        <input type="datetime-local" class="schedule-datetime" id="qp-schedule-dt">
                        <div class="schedule-form-actions">
                            <button class="btn btn-sm btn-primary" id="qp-schedule-confirm">Confirm schedule</button>
                            <button class="btn btn-sm btn-outline" id="qp-schedule-cancel">Cancel</button>
                        </div>
                    </div>
                </div>
            </div>`;

        this._pendingFile = this._pendingPath = null;
        this._wireQuick();
        await this._loadQuickPresets();
    },

    _wireQuick() {
        const file = document.getElementById('qp-file');
        const drop = document.getElementById('qp-drop');
        file.addEventListener('change', () => {
            if (file.files && file.files[0]) this._qpSetFile(file.files[0]);
        });
        ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => {
            e.preventDefault(); drop.classList.add('dragover');
        }));
        ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => {
            e.preventDefault(); drop.classList.remove('dragover');
        }));
        drop.addEventListener('drop', e => {
            const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
            if (f) this._qpSetFile(f);
        });
        const local = document.getElementById('qp-pick-local');
        if (local) local.addEventListener('click', () => this._qpPickDesktop());
        document.getElementById('qp-remove').addEventListener('click', () => this._qpClearFile());
        document.getElementById('qp-tag-browse').addEventListener('click', () => this._openTagLibrary('qp-tags'));
        document.getElementById('qp-go').addEventListener('click', () => this._qpPublish(null));
        // 4.21.0: a rating change re-gates the chips.
        document.getElementById('qp-rating').addEventListener('change', () =>
            this._qpApplyMediaGating((this._pendingFile && this._pendingFile.name) || this._pendingPath || ''));

        const sform = document.getElementById('qp-schedule-form');
        const sdt = document.getElementById('qp-schedule-dt');
        document.getElementById('qp-schedule').addEventListener('click', () => {
            const showing = sform.style.display !== 'none';
            sform.style.display = showing ? 'none' : '';
            if (!showing && !sdt.value) sdt.value = this._defaultScheduleLocal();
        });
        document.getElementById('qp-schedule-cancel').addEventListener('click', () => { sform.style.display = 'none'; });
        document.getElementById('qp-schedule-confirm').addEventListener('click', () => this._qpPublish(sdt.value));

        const title = document.getElementById('qp-title');
        title.dataset.touched = '';
        title.addEventListener('input', () => { title.dataset.touched = '1'; });
    },

    async _qpSetFile(f) {
        const kind = window.MediaKinds ? MediaKinds.kindOf(f.name) : (/\.(png|jpe?g|gif|webp)$/i.test(f.name) ? 'image' : null);
        if (!kind) {
            this._toast('error', 'Please choose an image, a video or an audio file (' + (window.MediaKinds ? MediaKinds.HINT : 'PNG, JPG, GIF or WebP') + ').'); return;
        }
        this._pendingFile = f; this._pendingPath = null; this._pendingMedia = null; this._pendingPoster = null;
        if (this._previewUrl) URL.revokeObjectURL(this._previewUrl);
        this._qpApplyMediaGating(f.name);                          // 4.18.0: grey the chips of sites that can't take it
        if (kind === 'image') {
            this._previewUrl = URL.createObjectURL(f);
            this._qpShowPreview(this._previewUrl, f.name);
            return;
        }
        this._qpShowPreview('', f.name);
        const m = await MediaKinds.measure(f, f.name);           // 4.18.0: measure + poster in the browser
        if (this._pendingFile !== f) return;
        this._pendingMedia = m.media; this._pendingPoster = m.poster;
        if (m.posterUrl) { this._previewUrl = m.posterUrl; this._qpShowPreview(m.posterUrl, f.name); }
        const hint = document.querySelector('#qp-drop-inner .artwork-drop-hint');
        if (hint) hint.textContent = MediaKinds.badge(m.media) + ' · ' + f.name;
        if (!m.poster) this._toast('error', 'Could not read that ' + kind + ' file to make a poster' + (m.error ? ': ' + m.error : ''));
    },
    async _qpPickDesktop() {
        try {
            const r = await window.pywebview.api.open_image_dialog();
            const path = Array.isArray(r) ? r[0] : r;
            if (!path) return;
            this._pendingPath = path; this._pendingFile = null;
            this._qpShowPreview('', String(path).split(/[\\/]/).pop());
        } catch (e) { this._toast('error', 'File dialog failed: ' + (e.message || e)); }
    },
    _qpShowPreview(url, label) {
        const img = document.getElementById('qp-preview');
        const inner = document.getElementById('qp-drop-inner');
        const title = document.getElementById('qp-title');
        if (title && !title.dataset.touched && !title.value) {
            title.value = (label || '').replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ');
        }
        if (url) { img.src = url; img.hidden = false; inner.style.display = 'none'; }
        else {
            img.hidden = true; inner.style.display = '';
            inner.querySelector('.artwork-drop-hint').textContent = 'Selected: ' + (label || 'file');
        }
        document.getElementById('qp-remove').hidden = false;
    },
    _qpClearFile() {
        this._pendingFile = this._pendingPath = null;
        if (this._previewUrl) { URL.revokeObjectURL(this._previewUrl); this._previewUrl = null; }
        const img = document.getElementById('qp-preview');
        const inner = document.getElementById('qp-drop-inner');
        if (img) { img.hidden = true; img.src = ''; }
        if (inner) {
            inner.style.display = '';
            const h = inner.querySelector('.artwork-drop-hint');
            if (h) h.textContent = window.MediaKinds ? MediaKinds.HINT : 'PNG, JPG, GIF or WebP';
        }
        document.getElementById('qp-file').value = '';
        document.getElementById('qp-remove').hidden = true;
        this._qpApplyMediaGating('');
    },

    /* 4.18.0 (MEDIATYPES): a chip for a site that cannot take this file's kind is switched
     * off and locked, with the site's own sentence as its tooltip — the manager would
     * refuse it before any network call anyway; this says so before the tap. */
    async _qpApplyMediaGating(filename) {
        if (!window.MediaKinds) return;
        const kind = MediaKinds.kindOf(filename), ext = MediaKinds.extOf(filename);
        const ratingSel = document.getElementById('qp-rating');
        const rating = ratingSel ? ratingSel.value : null;                 // 4.21.0: rating gates too
        this._qpGate = { kind, ext, rating };
        const chips = () => document.querySelectorAll('#qp-platforms .qp-plat-chip');
        const set = (chip, ok, reason) => {
            chip.classList.toggle('is-media-refused', !ok);
            if (!ok && chip.dataset.on === '1') chip.click();      // before disabling: a disabled button drops clicks
            chip.disabled = !ok;
            chip.title = ok ? '' : reason;
            if (!ok) chip.style.opacity = '.35';
        };
        const support = await MediaKinds.support();
        if (!this._qpGate || this._qpGate.ext !== ext || this._qpGate.rating !== rating) return;
        chips().forEach(c => { const a = MediaKinds.acceptance(support, c.dataset.plat, kind, ext, rating); set(c, a.ok, a.reason); });
    },

    async _loadQuickPresets() {
        const chipBox = document.getElementById('qp-personas');
        let personas = [], accounts = [];
        try {
            const [pRes, aRes] = await Promise.all([API.getPersonas(), API.getAccounts()]);
            personas = (pRes && pRes.personas) || [];
            accounts = (aRes && aRes.accounts) || [];
        } catch (e) { /* fall through to empty */ }
        if (!chipBox?.isConnected) return;     // left the page while this was loading

        const { per, all, multi, multiAll, names } = this._qpBuildMap(accounts);
        // Presets to offer: each persona that has ≥1 art account, then "All accounts".
        const options = [];
        for (const p of personas) {
            const id = 'p' + p.persona_id;
            if (per[id] && Object.keys(per[id]).length) {
                options.push({
                    id, label: p.name, color: p.color || '#6c8cff', map: per[id], multi: multi[id] || {},
                    // Server-side persona posting defaults (gap-wave-3 §1) —
                    // seed the preset when this browser has no saved one.
                    defaults: {
                        platforms: (p.default_platforms || '').split(',').filter(Boolean),
                        rating: p.default_rating || '',
                        time: p.preferred_post_time || '',
                        tz: p.preferred_post_tz || '',
                    },
                });
            }
        }
        if (Object.keys(all).length) {
            options.push({ id: 'all', label: 'All accounts', color: '#888', map: all, multi: multiAll });
        }

        if (!options.length) {
            chipBox.innerHTML = `<p class="muted">No art accounts connected yet.
                <a href="#/accounts">Connect an account</a> to publish, or
                <a href="#/artwork/new">use the full form</a>.</p>`;
            document.getElementById('qp-go').disabled = true;
            document.getElementById('qp-schedule').disabled = true;
            return;
        }

        this._qpState = { options, presetId: null, names };
        chipBox.innerHTML = options.map(o =>
            `<button type="button" class="qp-persona-chip" data-preset="${o.id}"
                style="display:inline-flex;align-items:center;gap:.4rem;padding:.35rem .7rem;border-radius:999px;
                border:1px solid var(--border);background:var(--surface);cursor:pointer;">
                <span style="width:10px;height:10px;border-radius:50%;background:${this.esc(o.color)};"></span>
                ${this.esc(o.label)}
                <span class="muted" style="font-size:.8rem;">${Object.keys(o.map).length}</span>
            </button>`).join('');
        chipBox.querySelectorAll('[data-preset]').forEach(btn =>
            btn.addEventListener('click', () => this._qpSelectPreset(btn.dataset.preset)));

        // Restore the last-used preset, else the first option.
        let last = null;
        try { last = localStorage.getItem('pp-quickpub-last'); } catch (e) { /* ignore */ }
        const start = options.find(o => o.id === last) ? last : options[0].id;
        this._qpSelectPreset(start);
    },

    _qpSelectPreset(presetId) {
        const st = this._qpState;
        const opt = st && st.options.find(o => o.id === presetId);
        if (!opt) return;
        st.presetId = presetId;

        document.querySelectorAll('#qp-personas .qp-persona-chip').forEach(c => {
            const on = c.dataset.preset === presetId;
            c.style.borderColor = on ? 'var(--accent)' : 'var(--border)';
            c.style.background = on ? 'color-mix(in srgb, var(--accent) 16%, var(--surface))' : 'var(--surface)';
            c.style.fontWeight = on ? '600' : '400';
        });

        const saved = this._qpLoadPreset(presetId);
        const pdef = opt.defaults || {};
        // localStorage (this browser's memory) wins; the persona's synced
        // server-side defaults seed a fresh browser (gap-wave-3 §1).
        const rating = saved.rating || pdef.rating;
        if (rating) document.getElementById('qp-rating').value = rating;
        if (typeof saved.tags === 'string') document.getElementById('qp-tags').value = saved.tags;
        let off = new Set(saved.off || []);
        if (!saved.off && (pdef.platforms || []).length) {
            // No browser preset: default ON = the persona's chosen platforms.
            off = new Set(Object.keys(opt.map).filter(c => !pdef.platforms.includes(c)));
        }

        // Platform toggle chips = this preset's platforms, in the hub's display order.
        const codes = this._PLATFORMS.filter(c => c in opt.map);
        const box = document.getElementById('qp-platforms');
        box.innerHTML = codes.map(code => {
            const p = this._plat(code);
            const on = !off.has(code);
            return `<button type="button" class="qp-plat-chip" data-plat="${code}" data-on="${on ? '1' : '0'}"
                style="display:inline-flex;align-items:center;gap:.35rem;padding:.3rem .65rem;border-radius:999px;
                border:1px solid ${on ? 'var(--accent)' : 'var(--border)'};
                background:${on ? 'color-mix(in srgb, var(--accent) 16%, var(--surface))' : 'var(--surface)'};
                opacity:${on ? '1' : '.5'};cursor:pointer;">
                ${p.emoji || ''} ${this.esc(p.label)}</button>${this._qpAcctSelect(opt, code)}`;
        }).join('');
        box.querySelectorAll('[data-plat]').forEach(chip =>
            chip.addEventListener('click', () => {
                const on = chip.dataset.on !== '1';
                chip.dataset.on = on ? '1' : '0';
                chip.style.borderColor = on ? 'var(--accent)' : 'var(--border)';
                chip.style.background = on ? 'color-mix(in srgb, var(--accent) 16%, var(--surface))' : 'var(--surface)';
                chip.style.opacity = on ? '1' : '.5';
            }));
        if (this._pendingFile) this._qpApplyMediaGating(this._pendingFile.name);   // 4.18.0
        // POSTDEFAULTS: the persona's usual sites were reached only by avatar → Accounts → the persona's name.
        const usual = document.getElementById('qp-usual');
        if (usual) {
            const pid = presetId.startsWith('p') ? presetId.slice(1) : '';
            usual.hidden = !pid;
            usual.innerHTML = pid ? `<a href="#/persona/${encodeURIComponent(pid)}">Change the usual sites</a>` +
                (saved.off ? ' · This browser remembers the sites you last published to, and that comes before the usual sites.' : '')
                : '';
        }
    },

    _qpCheckedPlatforms() {
        return Array.from(document.querySelectorAll('#qp-platforms .qp-plat-chip'))
            .filter(c => c.dataset.on === '1').map(c => c.dataset.plat);
    },

    /* Publish (or schedule when a datetime-local value is passed). Reuses the
     * artwork upload + publish/schedule endpoints — the persona's map supplies
     * the per-platform account. */
    async _qpPublish(scheduledLocal) {
        const msg = document.getElementById('qp-msg');
        const st = this._qpState;
        if (!st || !st.presetId) { msg.textContent = 'Pick who’s posting.'; return; }
        if (!this._pendingFile && !this._pendingPath) { msg.textContent = 'Choose an image first.'; return; }
        const platforms = this._qpCheckedPlatforms();
        if (!platforms.length) { msg.textContent = 'Keep at least one site ticked.'; return; }

        // Confirm BEFORE the upload, and only for an immediate publish — a
        // schedule is reversible from the Queue page. This is the sharpest of
        // the six: the ticks came back from localStorage and may be unread,
        // so the dialog's button carries the count and the persona.
        let qpComments;      // spec 021: the dialog's comment per site (undefined = defaults)
        let qpJournal;       // spec 027: the dialog's journal (undefined = none)
        let descOverrides;   // "this post only" text per announcer, from the dialog (4.3.0; all three since 4.3.7)
        if (!scheduledLocal) {
            const opt = (st.options || []).find(o => o.id === st.presetId) || {};
            const ok = await Components.confirmPublish({
                title: (this._pendingFile && this._pendingFile.name) || (this._pendingPath || '').split(/[\\/]/).pop() || 'New artwork',
                subtitle: 'Quick publish',
                textBoxes: this._pubTextBoxes(platforms),
                commentBoxes: window.Comments ? await Comments.boxesFor(platforms) : [],   // spec 021
                journalBox: await Components.journalBox('art'),                               // spec 027
                persona: opt.id && opt.id !== 'all' ? opt.label : '',
                targets: platforms.map(code => {
                    const p = (window.platformByCode && window.platformByCode(code)) || { label: code, emoji: '' };
                    return { code, label: p.label, emoji: p.emoji,
                             account: (st.names || {})[this._qpAccountId(opt, code)] || '' };
                }),
            });
            if (!ok) { msg.textContent = 'Not published.'; return; }
            descOverrides = this._pubDescOverrides(ok);
            qpComments = ok.comments;
            qpJournal = ok.journal;
        }

        let scheduledIso = null;
        if (scheduledLocal) {
            const when = Utils.time.toUtc(scheduledLocal);   // the picker is in the saved zone
            if (!when) { msg.textContent = 'Invalid date/time.'; return; }
            if (when.getTime() < Date.now()) { msg.textContent = 'Pick a time in the future.'; return; }
            scheduledIso = when.toISOString();
        }

        const opt = st.options.find(o => o.id === st.presetId);
        const rating = document.getElementById('qp-rating').value;
        const tagsRaw = document.getElementById('qp-tags').value;
        const tags = this._parseTags(tagsRaw);
        // Always send a real title — fall back to the file name so an emptied
        // field can't create an untitled folder.
        let title = (document.getElementById('qp-title').value || '').trim();
        if (!title) {
            const fname = this._pendingFile ? this._pendingFile.name
                : (this._pendingPath ? String(this._pendingPath).split(/[\\/]/).pop() : '');
            title = (fname || '').replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim() || 'Untitled';
        }
        const meta = {
            title, description: '', rating,
            tags: tags.length ? { default: tags } : {}, platforms,
        };
        const accountIds = {};
        for (const code of platforms) accountIds[code] = this._qpAccountId(opt, code);

        const go = document.getElementById('qp-go');
        const sch = document.getElementById('qp-schedule');
        go.disabled = sch.disabled = true;
        msg.textContent = scheduledIso ? 'Scheduling…' : 'Publishing…';

        let name;
        if (this._pendingMedia) meta.media = this._pendingMedia;   // 4.18.0
        try {
            if (this._pendingPath) {
                const cr = await API.createArtworkFromPath({ path: this._pendingPath, metadata: meta });
                name = cr.name;
                await this._posterAfterCreate(cr);
            } else {
                name = (await API.uploadArtwork(this._pendingFile, meta, this._pendingPoster || null,
                    pct => { msg.textContent = `Uploading… ${pct}%`; })).name;
            }
        } catch (err) {
            msg.textContent = 'Upload failed: ' + err.message;
            go.disabled = sch.disabled = false;
            return;
        }

        // Remember this preset's choices + that it was the last one used.
        this._qpSavePreset(st.presetId, {
            rating, tags: tagsRaw,
            off: this._PLATFORMS.filter(c => (c in opt.map) && !platforms.includes(c)),
        });
        try { localStorage.setItem('pp-quickpub-last', st.presetId); } catch (e) { /* ignore */ }

        try {
            if (scheduledIso) {
                let ok = 0, fail = 0;
                for (const code of platforms) {
                    try {
                        await API.scheduleArtwork({ artwork_name: name, platform: code,
                            scheduled_at: scheduledIso, account_id: accountIds[code],
                            persona_id: this._qpPersonaId(opt) });
                        ok++;
                    } catch (e) { if (!e.cancelled) fail++; }   // SCHEDTWICE: "no" skips the site
                }
                this._toast(fail ? 'error' : 'success',
                    `Scheduled ${ok} site${ok === 1 ? '' : 's'}` + (fail ? `, ${fail} failed` : ''));
            } else {
                const res = await API.publishArtwork({ artwork_name: name, platforms, account_ids: accountIds,
                    persona_id: this._qpPersonaId(opt),
                    description_overrides: descOverrides,
                    comments: qpComments,
                    journal: qpJournal,
                    discord: this._discordChoice(),
                    confirm_live: true });
                const ok = res.successes || 0;
                const fail = Components.showPublishResults(msg, res.results);
                this._toast(fail ? 'error' : 'success',
                    fail ? `${fail} of ${ok + fail} sites failed — see below` : `Published to ${ok} site${ok === 1 ? '' : 's'}`);
                if (fail) {
                    // Stay so the panel can be read; the piece is saved and the
                    // failed sites can be retried from its detail page.
                    msg.textContent = 'Some sites failed:';
                    go.disabled = sch.disabled = false;
                    return;
                }
            }
            window.location.hash = `#/artwork/image/${encodeURIComponent(name)}`;
        } catch (err) {
            msg.textContent = 'Saved, but publish failed: ' + err.message;
            go.disabled = sch.disabled = false;
        }
    },
};
