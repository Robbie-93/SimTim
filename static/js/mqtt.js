/* ==========================================================================
   SIMTIM MQTT LAYER (Databron-keuze AUTO / API / MQTT & live overlay)
   --------------------------------------------------------------------------
   De backend levert via /api/mqtt_live de laatste MQTT-waarden van de trein
   waarin je in de game zit. Deze laag legt die waarden over de API-data heen:
     - eigen snelheid
     - afstand + snelheid eerstvolgende sein
     - snelheid (en dus de indicatie) van het sein daarna
     - de klok
   Welk sein MQTT bedoelt, volgt uit de API-seinnaam + passeer-detectie
   (afstand springt omhoog = sein gepasseerd, ook als de API nog achterloopt).
   ========================================================================== */

function _mqttTs() {
    return new Date().toLocaleTimeString([], { hour12: false });
}

const SimTimMQTT = {
    STORAGE_KEY: 'simtim_data_source', // alleen nog om een oude handmatige keuze op te ruimen

    // Afstand springt minstens zoveel omhoog -> sein gepasseerd
    PASS_JUMP_M: 30,
    // De API-afstand loopt achter op MQTT. In de praktijk blijft de API-positie soms 6-8 s
    // gelijk; met cache en poll erbij kan hij ~12 s oud zijn. Het venster groeit mee met de snelheid.
    API_MAX_AGE_S: 12,
    WINDOW_BEHIND_MIN_M: 150,
    WINDOW_AHEAD_M: 30,
    // Ritme: hoe vaak de live-waarden opgehaald worden en hoe vaak de canvas tussendoor tekent
    LIVE_POLL_MS: 500,   // 2x per seconde naar /api/mqtt_live
    FRAME_MS: 150,       // ~7 beelden per seconde, alleen bij bron MQTT
    // AUTO: zoveel live-updates achter elkaar passend/niet passend voordat we omschakelen
    MATCH_ON: 2,    // 2 x 500 ms = 1 s
    MATCH_OFF: 24,  // 24 x 500 ms = 12 s = ruim twee API-verversingen
    // Vloeiend tekenen: tussen twee live-updates maximaal zoveel seconden met de snelheid doortellen
    MAX_EXTRAPOLATE_S: 0.75,
    // Sein kwijt in de API: zoveel meter mag de voorspelde seinafstand afwijken van MQTT
    CHAIN_TOLERANCE_M: 75,

    mode: 'AUTO',        // vast: SimTim bepaalt zelf de bron
    live: null,          // laatste antwoord van /api/mqtt_live
    source: 'API',       // effectieve bron van de treinvelden (voor label en log)
    _clockFromMqtt: false,
    _track: { apiSignal: null, offset: 0, prevDist: null },
    _lastLiveTs: null,
    _matchStreak: 0,
    _missStreak: 0,
    _consistent: false,
    _liveReceivedAt: 0,
    _apiKmh: 0,          // API-snelheid van de gekozen trein (reserve voor het venster)  // Date.now() waarop this.live binnenkwam (voor vloeiend doortellen)
    // Laatst bekende seinketen in odometer-coördinaten, voor als de API het sein kwijt is
    _chain: null,

    /* SimTim kiest zelf de bron (altijd AUTO); er is geen knop meer */
    init() {
        // Oude handmatige keuze (API/MQTT) uit eerdere versie opruimen, zodat die niets meer vastzet
        try { localStorage.removeItem(this.STORAGE_KEY); } catch (e) { /* geen opslag: niets te doen */ }
        console.log(`[MQTT] ${_mqttTs()} Data source: automatic (MQTT when available and linked, otherwise API)`);
    },

    /* Bij een andere trein of andere modus opnieuw beginnen met de seinkoppeling */
    resetTracking() {
        this._track = { apiSignal: null, offset: 0, prevDist: null };
        this._chain = null;
        this._matchStreak = 0;
        this._missStreak = 0;
        this._consistent = false;
    },

    /* Nieuw antwoord van /api/mqtt_live opslaan */
    setLive(live) {
        this.live = live;
        this._liveReceivedAt = Date.now();
    },

    /* Seconden sinds de laatste live-update (begrensd), om met de snelheid door te tellen */
    _elapsedS() {
        if (!this._liveReceivedAt) return 0;
        return Math.min(this.MAX_EXTRAPOLATE_S, Math.max(0, (Date.now() - this._liveReceivedAt) / 1000));
    },

    _mps() {
        const v = this.live && this.live.velocity;
        if (v !== null && v !== undefined) return Math.abs(v) / 3.6;
        return (this._apiKmh || 0) / 3.6; // geen MQTT-velocity: API-snelheid als benadering
    },

    /* Seinafstand voor de weergave: odometer-doorgeteld (backend) + snelheid sinds ontvangst */
    _effectiveDist() {
        const live = this.live;
        const base = (live.next_signal_distance_smooth !== null && live.next_signal_distance_smooth !== undefined)
            ? live.next_signal_distance_smooth : live.next_signal_distance;
        return Math.max(0, base - this._mps() * this._elapsedS());
    },

    /* Odometer nu (doorgeteld met de snelheid sinds ontvangst); null als onbekend */
    _effectiveOdo() {
        const odo = this.live && this.live.odometer;
        if (odo === null || odo === undefined) return null;
        return odo + this._mps() * this._elapsedS();
    },

    isAvailable() {
        return this.mode !== 'API' && !!(this.live && this.live.available);
    },

    /* Klok uit MQTT? (bepaald bij de laatste overlay / live-update) */
    useMqttClock() {
        return this._clockFromMqtt;
    },

    _setSource(src, reason) {
        if (this.source !== src) {
            console.log(`[MQTT] ${_mqttTs()} Source ${this.source} -> ${src}${reason ? ` (${reason})` : ''}`);
            this.source = src;
        }
    },

    /* Klokbron bepalen; zonder gekozen trein mag AUTO de MQTT-klok al gebruiken */
    _updateClockSource(hasTrain) {
        const live = this.live;
        // Minuten-topic komt maar 1x per minuut binnen: alleen "te oud" na ruim een minuut
        const clockOk = this.isAvailable() && live.clock && live.clock.age < 90;
        let use = false;
        if (clockOk) {
            if (this.mode === 'MQTT') use = true;
            else use = !hasTrain || this._consistent;
        }
        if (use !== this._clockFromMqtt) {
            console.log(`[MQTT] ${_mqttTs()} Clock source -> ${use ? 'MQTT' : 'API'}`);
            this._clockFromMqtt = use;
            // Terug naar API: direct de servertijd ophalen i.p.v. tot 60 s wachten
            if (!use && typeof syncServerClockTime === 'function') syncServerClockTime();
        }
    },

    /* SimRail-snelheid omzetten naar het formaat van de canvas (32767 = Vmax) */
    _speed(v) {
        if (v === null || v === undefined) return null;
        const r = Math.round(v);
        return r === 32767 ? 'Vmax' : r;
    },

    /* Hoeveel meter de API-afstand achter mag lopen: afgelegde weg in API_MAX_AGE_S bij de huidige snelheid */
    _windowBehind() {
        // MQTT-snelheid als die er is; anders de API-snelheid (sommige locs sturen geen velocity)
        const mqttKmh = (this.live && this.live.velocity) ? Math.abs(this.live.velocity) : 0;
        const kmh = Math.max(mqttKmh, this._apiKmh || 0);
        return Math.max(this.WINDOW_BEHIND_MIN_M, (kmh / 3.6) * this.API_MAX_AGE_S);
    },

    _inWindow(signal, dist) {
        return dist >= signal.dist - this._windowBehind() && dist <= signal.dist + this.WINDOW_AHEAD_M;
    },

    /* Eerste koppeling: bij welk sein (vanaf het API-sein) past de MQTT-afstand? */
    _initialOffset(signals, s0Idx, dist) {
        for (let k = 0; k <= 2; k++) {
            const sig = signals[s0Idx + k];
            if (sig && this._inWindow(sig, dist)) return k;
        }
        return 0;
    },

    /* Alle afstandsvelden van een element verschuiven (perrons hebben ook start_dist/end_dist) */
    DIST_FIELDS: ['dist', 'start_dist', 'end_dist'],
    _shiftEl(e, delta) {
        const out = { ...e };
        // Seinbeeld-override wordt elke keer opnieuw bepaald (niet meenemen uit een oude kopie)
        delete out.aspect_override;
        for (const f of this.DIST_FIELDS) {
            if (typeof out[f] === 'number') out[f] = Math.round(out[f] + delta);
        }
        return out;
    },

    /* Snelheden van MQTT op het gekoppelde sein en het sein daarna zetten (in de kopie) */
    _applySignalSpeeds(shiftedSignals, anchorIdx) {
        const live = this.live;
        const a = shiftedSignals[anchorIdx];
        const nextSpeed = this._speed(live.next_signal_speed);
        if (nextSpeed !== null) a.speed = nextSpeed;

        // Sein daarna: alleen als het eerstvolgende sein niet op stop staat (anders geeft MQTT 0 = onbekend)
        const afterSpeed = this._speed(live.next_signal_next_speed);
        const b = shiftedSignals[anchorIdx + 1];
        if (b && afterSpeed !== null && nextSpeed !== null && nextSpeed !== 0) {
            b.speed = afterSpeed;
        }

        // Seinbeeld van het eerstvolgende sein bij Vmax, afhankelijk van het sein daarna
        // (kan alleen met MQTT; de API kent de snelheid van het sein daarna niet):
        //   sein daarna 0 (stop)            -> geel
        //   sein daarna 40 of 60            -> geel knipperend
        //   sein daarna beperking (bv. 100) -> groen knipperend
        //   sein daarna Vmax                -> gewoon groen
        if (nextSpeed === 'Vmax') {
            if (afterSpeed === 0) {
                a.aspect_override = 'yellow';
            } else if (afterSpeed === 40 || afterSpeed === 60) {
                a.aspect_override = 'flash-yellow';
            } else if (typeof afterSpeed === 'number') {
                a.aspect_override = 'flash-green';
            }
        }
        return a;
    },

    /* Weergave-object samenstellen */
    _buildDisplay(data, elements, anchor, extra = {}) {
        const live = this.live;
        return {
            ...data,
            map_elements: elements,
            speed: (live.velocity !== null && live.velocity !== undefined) ? Math.round(live.velocity) : data.speed,
            signal: { ...(data.signal || {}), name: anchor.name, dist: anchor.dist, speed: anchor.speed },
            _source: 'MQTT',
            ...extra
        };
    },

    /* Huidige keten bewaren in odometer-coördinaten (zonder andere treinen: die posities verouderen) */
    _storeChain(data, shifted, anchorIdx, rawDist) {
        const odo = this._effectiveOdo();
        if (odo === null) return;
        const elements = shifted.filter(e => e.type !== 'traffic');
        const isNew = !this._chain || this._chain.trainNum !== data.train_num;
        this._chain = {
            trainNum: data.train_num,
            odo,                // odometerstand waarop de afstanden in elements golden
            elements,
            anchorIdx,          // index in de seinen-lijst van deze keten
            prevDist: rawDist,
            missStreak: 0
        };
        if (isNew) console.log(`[MQTT] ${_mqttTs()} Signal chain stored for train ${data.train_num} (backup for API signal loss)`);
    },

    /**
     * API meldt geen sein: met de bewaarde keten + odometer + MQTT-afstand gewoon doortekenen.
     * Geeft null terug als dat niet (meer) kan.
     */
    _chainOverlay(data) {
        const c = this._chain;
        const live = this.live;
        const odo = this._effectiveOdo();
        const rawDist = live.next_signal_distance;
        if (!c || c.trainNum !== data.train_num || odo === null || rawDist === null || rawDist === undefined) return null;

        const isNewLive = live.server_ts !== this._lastLiveTs;
        if (isNewLive) {
            this._lastLiveTs = live.server_ts;
            // Sein gepasseerd: koppelen aan het volgende sein van de keten
            if (c.prevDist !== null && rawDist > c.prevDist + this.PASS_JUMP_M) {
                c.anchorIdx += 1;
                console.log(`[MQTT] ${_mqttTs()} Signal passed during API signal loss, linking to next signal in stored chain`);
            }
            c.prevDist = rawDist;
        }

        // Afgelegde weg sinds het bewaren eraf: posities t.o.v. de trein nu
        const els = c.elements.map(e => this._shiftEl(e, c.odo - odo));
        const signals = els.filter(e => e.type === 'signal');
        const anchor = signals[c.anchorIdx];
        if (!anchor) {
            console.warn(`[MQTT] ${_mqttTs()} Stored chain exhausted - cannot bridge API signal loss`);
            this._chain = null;
            return null;
        }

        // Klopt de voorspelling nog met wat MQTT zegt?
        const effDist = this._effectiveDist();
        if (isNewLive) {
            if (Math.abs(anchor.dist - effDist) <= this.CHAIN_TOLERANCE_M) {
                c.missStreak = 0;
            } else {
                c.missStreak += 1;
                if (c.missStreak >= this.MATCH_OFF) {
                    console.warn(`[MQTT] ${_mqttTs()} Stored chain no longer matches MQTT (${Math.round(effDist)}m vs ${Math.round(anchor.dist)}m) - dropped`);
                    this._chain = null;
                    return null;
                }
            }
        }

        // Kleine afwijking rechtzetten: gekoppeld sein precies op de MQTT-afstand
        const delta = effDist - anchor.dist;
        const shifted = els.map(e => this._shiftEl(e, delta));
        const shiftedSignals = shifted.filter(e => e.type === 'signal');
        const a = this._applySignalSpeeds(shiftedSignals, c.anchorIdx);

        return this._buildDisplay(data, shifted, a, { _from_chain: true });
    },

    /**
     * Legt de MQTT-waarden over de (onveranderde) API-data.
     * Geeft altijd een nieuw object terug met _source = 'API' of 'MQTT'.
     * Mag vaak aangeroepen worden (tekenloop): status verandert alleen bij een nieuwe live-update.
     */
    overlay(data) {
        if (!data) return data;
        const live = this.live;
        const hasTrain = true;
        this._apiKmh = (typeof data.speed === 'number') ? Math.abs(data.speed) : 0;

        const fallback = (reason) => {
            this._updateClockSource(hasTrain);
            this._setSource('API', reason);
            return { ...data, _source: 'API' };
        };

        if (this.mode === 'API') return fallback('mode API');
        if (!live || !live.available) return fallback('MQTT not available');

        const rawDist = live.next_signal_distance;
        if (rawDist === null || rawDist === undefined) return fallback('no MQTT signal distance');

        const apiName = data.signal && data.signal.name;
        const mapEls = data.map_elements || [];
        const signals = mapEls.filter(e => e.type === 'signal');
        const s0Idx = apiName ? signals.findIndex(s => s.name === apiName) : -1;

        // --- API is het sein kwijt: overbruggen met de bewaarde keten ---
        if (s0Idx < 0) {
            this._updateClockSource(hasTrain);
            if (this.mode === 'AUTO' && !this._consistent) return fallback('API signal lost, MQTT not yet linked');
            const bridged = this._chainOverlay(data);
            if (!bridged) return fallback('API signal lost, no usable stored chain');
            this._setSource('MQTT', 'bridging API signal loss with stored chain');
            return bridged;
        }

        // --- Seinkoppeling: welk sein bedoelt MQTT? ---
        const t = this._track;
        const isNewLive = live.server_ts !== this._lastLiveTs;
        if (t.apiSignal !== apiName) {
            // API meldt een (nieuw) sein: opnieuw koppelen
            t.apiSignal = apiName;
            t.offset = this._initialOffset(signals, s0Idx, rawDist);
            t.prevDist = rawDist;
        } else if (isNewLive && t.prevDist !== null && rawDist > t.prevDist + this.PASS_JUMP_M) {
            // Afstand sprong omhoog: sein gepasseerd terwijl de API nog het oude sein meldt
            t.offset += 1;
            console.log(`[MQTT] ${_mqttTs()} Signal passed (MQTT ahead of API), linking to signal +${t.offset} after ${apiName}`);
        }
        if (isNewLive) t.prevDist = rawDist;

        const anchorIdx = s0Idx + t.offset;
        const anchor = signals[anchorIdx];
        if (!anchor) return fallback('linked signal outside chain');

        // --- Zelfde trein? (alleen in AUTO van belang) ---
        if (isNewLive) {
            this._lastLiveTs = live.server_ts;
            if (this._inWindow(anchor, rawDist)) {
                this._missStreak = 0;
                this._matchStreak += 1;
                if (!this._consistent && this._matchStreak >= this.MATCH_ON) {
                    this._consistent = true;
                    console.log(`[MQTT] ${_mqttTs()} MQTT distance matches selected train`);
                }
            } else {
                this._matchStreak = 0;
                this._missStreak += 1;
                if (this._consistent && this._missStreak >= this.MATCH_OFF) {
                    this._consistent = false;
                    console.warn(`[MQTT] ${_mqttTs()} MQTT distance (${Math.round(rawDist)}m) does not match ${anchor.name} (${anchor.dist}m) - other train?`);
                }
            }
        }

        this._updateClockSource(hasTrain);
        if (this.mode === 'AUTO' && !this._consistent) {
            return fallback('MQTT train does not match selected train (yet)');
        }

        // --- Overlay: alles verschuiven zodat het gekoppelde sein op de (vloeiende) MQTT-afstand staat ---
        const effDist = this._effectiveDist();
        const delta = effDist - anchor.dist;
        const shifted = mapEls.map(e => this._shiftEl(e, delta));
        const shiftedSignals = shifted.filter(e => e.type === 'signal');
        const a = this._applySignalSpeeds(shiftedSignals, anchorIdx);

        // Keten bewaren voor als de API straks het sein kwijt is
        // (andere treinen vallen eruit, seinen niet: de seinindex blijft gelijk)
        this._storeChain(data, shifted, anchorIdx, rawDist);

        this._setSource('MQTT', 'MQTT linked to selected train');
        return this._buildDisplay(data, shifted, a);
    }
};
