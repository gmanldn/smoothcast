"""SuperQuiz page, first half of the script (#9442). One slice of ``superquiz_page.HTML``; split only to keep modules small.

Ported from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later).
"""
from __future__ import annotations

PART = r"""  <script>
    (() => {
      const MAX_PLAYERS = 4;
      const DEFAULT_ROUNDS_PER_PLAYER = 10;
      const SOLO_ROUNDS_PER_PLAYER = 100;
      const ANSWER_REVEAL_DELAY_MS = 2200; // Clear, readable answer before auto-advance.
      const CACHE_BUSTER = document.documentElement.dataset.cacheBuster || "$cache_buster";
      const state = { players: [], scores: [], correctCounts: [], wrongCounts: [], skippedCounts: [], streaks: [], bestStreaks: [], questions: [], currentQuestionIndex: 0, currentPlayerIndex: 0, locked: false, started: false, loading: false, requestController: null, lastMode: {}, answerTimer: null, gameEpoch: 0, roundsPerPlayer: DEFAULT_ROUNDS_PER_PLAYER, category: "", difficulty: "challenge", catalogNotice: "" };
      const QUESTION_MEMORY_STORAGE_KEY = "superquiz_seen_questions_v2"; // Schema key, independent of UI releases.
      const QUESTION_MEMORY_LIMIT = 4000;
      let seenQuestionSignatures = null;
      const els = {
        playerInputs: [1,2,3,4].map((index) => document.getElementById("player-" + index)),
        rounds: document.getElementById("rounds-per-player"), category: document.getElementById("quiz-category"), start: document.getElementById("start-match"), soloHundred: document.getElementById("solo-hundred"), startSolo: document.getElementById("start-solo"), game: document.getElementById("solo-table-game"), setup: document.getElementById("solo-table-setup"), reset: document.getElementById("reset-match"), next: document.getElementById("next-question"), scoreboard: document.getElementById("scoreboard"), scoreboardNote: document.getElementById("scoreboard-note"), turn: document.getElementById("turn-label"), progress: document.getElementById("progress-label"), question: document.getElementById("question-text"), questionCopy: document.getElementById("question-copy"), choices: document.getElementById("choices"), feedback: document.getElementById("feedback"), batchLabel: document.getElementById("batch-label"), settingsToggle: document.getElementById("settings-toggle"), settingsPanel: document.getElementById("settings-panel"), checkVersion: document.getElementById("check-version"), hardRefresh: document.getElementById("hard-refresh"), settingsServerVersion: document.getElementById("settings-server-version"), settingsCacheToken: document.getElementById("settings-cache-token"), settingsQuestionBank: document.getElementById("settings-question-bank"), versionPill: document.getElementById("version-pill")
      };
      const escapeHtml = (value) => String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&#39;");
      const normalizeQuestionText = (value) => String(value || "").trim().toLowerCase();
      const questionSignature = (question) => [normalizeQuestionText(question && question.question), normalizeQuestionText(question && question.answer), normalizeQuestionText(question && question.category ? question.category : "General")];
      const signatureToken = (signature) => signature.join("\u241f");
      const loadSeenQuestionSignatures = () => {
        if (seenQuestionSignatures !== null) return seenQuestionSignatures;
        const merged = new Map();
        try {
          const keys = Array.from({length: localStorage.length}, (_, index) => localStorage.key(index))
            .filter((key) => key && key.startsWith("superquiz_seen_questions_v") && key !== QUESTION_MEMORY_STORAGE_KEY);
          keys.push(QUESTION_MEMORY_STORAGE_KEY);
          for (const key of keys) {
            try {
              const payload = JSON.parse(localStorage.getItem(key) || "[]");
              if (!Array.isArray(payload)) continue;
              for (const item of payload) {
                if (!Array.isArray(item) || item.length < 3) continue;
                const signature = item.slice(0, 3).map(normalizeQuestionText);
                merged.set(signatureToken(signature), signature);
              }
            } catch (error) { /* A damaged legacy key cannot erase other history. */ }
          }
        } catch (error) { /* Storage blocked: continue with session memory. */ }
        seenQuestionSignatures = Array.from(merged.values()).slice(-QUESTION_MEMORY_LIMIT);
        return seenQuestionSignatures;
      };
      const saveSeenQuestionSignatures = (signatures) => {
        seenQuestionSignatures = signatures.slice(-QUESTION_MEMORY_LIMIT);
        try {
          localStorage.setItem(QUESTION_MEMORY_STORAGE_KEY, JSON.stringify(seenQuestionSignatures));
          for (let index = localStorage.length - 1; index >= 0; index -= 1) {
            const key = localStorage.key(index);
            if (key && key.startsWith("superquiz_seen_questions_v") && key !== QUESTION_MEMORY_STORAGE_KEY) localStorage.removeItem(key);
          }
        } catch (error) { /* In-memory history still works. */ }
      };
      const rememberQuestionBatch = (questions) => {
        const existing = new Map(loadSeenQuestionSignatures().map((signature) => [signatureToken(signature), signature]));
        questions.forEach((question) => {
          const signature = questionSignature(question);
          const key = signatureToken(signature);
          existing.delete(key);
          existing.set(key, signature);
        });
        saveSeenQuestionSignatures(Array.from(existing.values()));
      };
      const buildSeenQuestionPayload = () => loadSeenQuestionSignatures();
      const LAST_OPENING_KEY = "superquiz_last_opening_v1";
      let lastOpeningPrompt = "";
      try { lastOpeningPrompt = localStorage.getItem(LAST_OPENING_KEY) || ""; } catch (error) { /* Server cookie covers blocked storage. */ }
      const rememberOpening = (question) => {
        lastOpeningPrompt = String(question.question || "");
        try { localStorage.setItem(LAST_OPENING_KEY, lastOpeningPrompt); } catch (error) { /* In-memory fallback. */ }
      };
      const normalizePlayers = () => { const players = els.playerInputs.map((input) => input.value.trim()).filter((value) => value.length > 0).slice(0, MAX_PLAYERS); return players.length ? players : ["Player 1"]; };
      const clampRounds = () => { const raw = Number.parseInt(els.rounds.value, 10); if (!Number.isFinite(raw) || raw <= 0) return DEFAULT_ROUNDS_PER_PLAYER; return Math.max(1, Math.min(SOLO_ROUNDS_PER_PLAYER, raw)); };
      const setFeedback = (message, tone) => { const icon = tone === "good" ? "✓ " : tone === "bad" ? "✕ " : ""; els.feedback.textContent = icon + message; els.feedback.className = "feedback visible " + (tone === "good" ? "good" : tone === "bad" ? "bad" : ""); };
      const hideFeedback = () => { els.feedback.textContent = ""; els.feedback.className = "feedback"; };
      const shuffle = (items) => { const copy = items.slice(); for (let index = copy.length - 1; index > 0; index -= 1) { const swapIndex = Math.floor(Math.random() * (index + 1)); const temp = copy[index]; copy[index] = copy[swapIndex]; copy[swapIndex] = temp; } return copy; };
      const buildChoices = (question) => shuffle(Array.from(new Set([question.answer].concat(Array.isArray(question.incorrect_answers) ? question.incorrect_answers : []).map((choice) => String(choice).trim()).filter(Boolean))));
      const isFinished = () => state.questions.length > 0 && state.currentQuestionIndex >= state.questions.length;
      const renderScoreboard = () => {
        renderSoloHud();
        if (!state.players.length) { els.scoreboard.innerHTML = '<div class="empty-state">Enter Player 1 for solo mode, or add players 2 to 4 for a table.</div>'; els.scoreboardNote.textContent = "Waiting for players"; return; }
        els.scoreboardNote.textContent = state.players.length === 1 ? "Solo scoring" : "Round-robin scoring";
        els.scoreboard.innerHTML = state.players.map((player, index) => { const active = state.started && index === state.currentPlayerIndex && !isFinished(); const status = active ? "Active turn" : (state.players.length === 1 ? "Solo player" : "Queued"); return '<article class="score-card' + (active ? " active" : "") + '"><h3>' + escapeHtml(player) + '</h3><div class="score-pill">' + state.scores[index] + '</div><div class="score-meta">' + status + '<br>Seat ' + (index + 1) + ' of ' + state.players.length + '</div></article>'; }).join("");
      };
      const soloProgress = document.getElementById("solo-progress");
      const soloConfig = document.getElementById("solo-config");
      const soloRevealTime = document.getElementById("solo-reveal-time");
      const soloDifficulty = document.getElementById("solo-difficulty");
      const soloStartCaption = document.getElementById("solo-start-caption");
      const soloHideExplanations = document.getElementById("solo-hide-explanations");
      const soloDisableShortcuts = document.getElementById("solo-disable-shortcuts");
      const roundPresets = [5, 10, 25, 50].map(n => [n, document.getElementById("round-" + n)]);
      const soloScore = document.getElementById("solo-score");
      const soloStreak = document.getElementById("solo-streak");
      const soloBest = document.getElementById("solo-best");
      const renderSoloHud = () => {
        const i = state.currentPlayerIndex;
        soloScore.textContent = String(state.scores[i] || 0);
        soloStreak.textContent = String(state.streaks[i] || 0);
        soloBest.textContent = String(state.bestStreaks[i] || 0);
      };
      const renderSoloConfig = () => {
        const count = clampRounds();
        roundPresets.forEach(([n,button]) => button.setAttribute("aria-pressed", String(n === count)));
        const pace = manualAnswerAdvance.checked ? "Manual Next" : ((Number(soloRevealTime.value) || ANSWER_REVEAL_DELAY_MS) / 1000) + "s reveal";
        soloConfig.textContent = (els.category.value || "All categories") + " · " + count + " questions per player · " + (soloDifficulty.value || "challenge") + " difficulty · " + pace;
        soloStartCaption.textContent = count + " questions · " + (soloDifficulty.value || "challenge");
      };
      const correctPanel = document.getElementById("correct-answer-panel");
      const correctValue = document.getElementById("correct-answer-value");
      const correctNote = document.getElementById("correct-answer-note");
      const manualAnswerAdvance = document.getElementById("manual-answer-advance");
      const hideCorrectPanel = () => { correctPanel.classList.remove("visible"); correctValue.textContent = ""; correctNote.textContent = ""; };
      const cancelAnswerTimer = () => { if (state.answerTimer) clearTimeout(state.answerTimer); state.answerTimer = null; state.gameEpoch += 1; state.locked = false; };
      const renderIdleState = () => { hideCorrectPanel(); state.started = false; state.locked = false; state.questions = []; state.currentQuestionIndex = 0; state.currentPlayerIndex = 0; state.catalogNotice = ""; els.turn.textContent = "Choose players to begin"; els.progress.textContent = "0 / 0"; soloProgress.max = 1; soloProgress.value = 0; els.question.textContent = "SuperQuiz is ready for solo or multiplayer play."; els.questionCopy.textContent = "Start a match to fetch questions and begin the flow."; els.choices.innerHTML = ""; els.batchLabel.textContent = "The game will pull from the live question bank and top up from online sources."; hideFeedback(); els.next.disabled = true; els.next.textContent = "Next question"; renderScoreboard(); };
      const renderQuestion = () => {
        hideCorrectPanel();
        if (!state.started || !state.players.length) { renderIdleState(); return; }
        if (state.currentQuestionIndex >= state.questions.length) { const bestScore = Math.max.apply(null, state.scores); const winners = state.players.filter((_, index) => state.scores[index] === bestScore); const solo = state.players.length === 1; els.turn.textContent = "Match complete"; els.progress.textContent = state.questions.length + " / " + state.questions.length; soloProgress.max = state.questions.length; soloProgress.value = state.questions.length; els.question.textContent = solo ? "You scored " + bestScore + " / " + state.questions.length : winners.length > 1 ? "It is a tie at " + bestScore + " points." : winners[0] + " wins the table!"; els.questionCopy.textContent = solo ? state.correctCounts[0] + " correct · " + state.wrongCounts[0] + " incorrect · " + state.skippedCounts[0] + " skipped · Best streak " + state.bestStreaks[0] : winners.length > 1 ? "Tie-breaker required. Everyone finished on " + bestScore + "." : "Final score: " + bestScore + " point" + (bestScore === 1 ? "" : "s") + "."; els.choices.innerHTML = ""; els.batchLabel.textContent = solo ? "Solo practice finished. Play again with the same mode." + (state.catalogNotice ? " " + state.catalogNotice : "") : "Match over. Press Play again to restart with the same or new players." + (state.catalogNotice ? " " + state.catalogNotice : ""); setFeedback(solo ? "Solo run complete." : winners.length > 1 ? "Tie game between " + winners.join(", ") + "." : winners[0] + " finished on top.", "good"); els.next.disabled = false; els.next.textContent = state.lastMode.soloHundred ? "Solo 100 again" : "Play again"; state.started = false; renderScoreboard(); return; }
        const question = state.questions[state.currentQuestionIndex]; const player = state.players[state.currentPlayerIndex]; const choices = buildChoices(question); els.turn.textContent = state.players.length === 1 ? "Solo · Question " + (state.currentQuestionIndex + 1) : "Turn: " + player; els.progress.textContent = (state.currentQuestionIndex + 1) + " / " + state.questions.length; soloProgress.max = state.questions.length; soloProgress.value = state.currentQuestionIndex; els.question.textContent = question.question; els.questionCopy.textContent = (question.category || "General") + "  ·  " + (question.difficulty || "medium"); const batchLabel = state.players.length === 1 ? "Solo play: " + state.questions.length + " question" + (state.questions.length === 1 ? "" : "s") + " in a single uninterrupted run." : "Round-robin play across " + state.players.length + " players."; els.batchLabel.textContent = state.catalogNotice ? batchLabel + " " + state.catalogNotice : batchLabel; els.choices.innerHTML = ""; choices.forEach((choice, index) => { const button = document.createElement("button"); button.type = "button"; button.className = "answer-btn"; button.textContent = choice; button.setAttribute("data-answer-key", String(index + 1)); button.setAttribute("aria-keyshortcuts", String(index + 1)); button.addEventListener("click", () => handleAnswer(choice, question, button)); els.choices.appendChild(button); }); hideFeedback(); els.next.disabled = false; els.next.textContent = "Skip question"; renderScoreboard(); els.question.focus({preventScroll:true});
      };
      const advanceQuestion = () => { state.currentQuestionIndex += 1; state.currentPlayerIndex = state.players.length ? (state.currentPlayerIndex + 1) % state.players.length : 0; renderQuestion(); };
      const handleAnswer = (choice, question, button) => {
        if (state.locked || !state.started || state.loading || button.disabled || state.questions[state.currentQuestionIndex] !== question) return;
        state.locked = true;
        const epoch = state.gameEpoch;
        const index = state.currentQuestionIndex;
        const correct = String(choice) === String(question.answer);
        const activePlayer = state.players[state.currentPlayerIndex];
        const playerIndex = state.currentPlayerIndex;
        if (correct) {
          state.scores[playerIndex] += 1; state.correctCounts[playerIndex] += 1;
          state.streaks[playerIndex] += 1;
          state.bestStreaks[playerIndex] = Math.max(state.bestStreaks[playerIndex], state.streaks[playerIndex]);
        } else { state.wrongCounts[playerIndex] += 1; state.streaks[playerIndex] = 0; }
        soloProgress.value = state.currentQuestionIndex + 1;
        Array.from(els.choices.querySelectorAll("button")).forEach((candidate) => {
          candidate.disabled = true;
          if (String(candidate.textContent) === String(question.answer)) candidate.classList.add("correct");
          else if (candidate === button) candidate.classList.add("wrong");
        });
        renderScoreboard();
        correctValue.textContent = String(question.answer || "");
        correctNote.textContent = (correct ? "You got it right. " : "Your answer: " + choice + ". ") + activePlayer + (correct ? " earns a point." : " misses this one.")
          + (!soloHideExplanations.checked && typeof question.explanation === "string" && question.explanation.trim() ? " — " + question.explanation.trim() : "")
          + " · Source: " + (question.source || "Local");
        correctPanel.classList.add("visible");
        setFeedback(correct ? "Correct — well played!" : "Not quite — see the correct answer.", correct ? "good" : "bad");
        els.next.disabled = true;
        els.next.textContent = "Read the answer…";
        state.answerTimer = setTimeout(() => {
          if (epoch !== state.gameEpoch || index !== state.currentQuestionIndex || !state.started) return;
          state.answerTimer = null;
          state.locked = false;
          if (manualAnswerAdvance.checked) { els.next.disabled = false; els.next.textContent = "Next question"; }
          else advanceQuestion();
        }, [2200, 4000, 6000].includes(Number(soloRevealTime.value)) ? Number(soloRevealTime.value) : ANSWER_REVEAL_DELAY_MS);
      };
      const setLoading = (loading) => {
        state.loading = loading;
        els.start.disabled = loading;
        els.startSolo.disabled = loading;
        els.soloHundred.disabled = loading;
        els.game.setAttribute("aria-busy", String(loading));
      };
      const startMatch = async (options = {}) => {
        if (state.loading) return;
        cancelAnswerTimer();
        const epoch = state.gameEpoch;
        const soloHundred = Boolean(options.soloHundred);
        const solo = soloHundred || Boolean(options.solo);
        state.lastMode = {solo, soloHundred};
        state.players = solo ? [els.playerInputs[0].value.trim() || "Player 1"] : normalizePlayers();
        state.scores = state.players.map(() => 0);
        state.correctCounts = state.players.map(() => 0);
        state.wrongCounts = state.players.map(() => 0);
        state.skippedCounts = state.players.map(() => 0);
        state.streaks = state.players.map(() => 0);
        state.bestStreaks = state.players.map(() => 0);
        state.currentQuestionIndex = 0;
        state.currentPlayerIndex = 0;
        state.roundsPerPlayer = soloHundred ? SOLO_ROUNDS_PER_PLAYER : clampRounds();
        state.category = els.category.value || "";
        state.difficulty = soloDifficulty.value || "challenge";
        state.started = false;
        state.questions = [];
        state.catalogNotice = "";
        const requestCount = state.players.length * state.roundsPerPlayer;
        const controller = new AbortController();
        state.requestController = controller;
        setLoading(true);
        els.game.hidden = false;
        els.setup.hidden = true;
        hideCorrectPanel();
        hideFeedback();
        els.next.disabled = true;
        els.turn.textContent = "Game on";
        els.progress.textContent = "0 / " + requestCount;
        soloProgress.max = requestCount; soloProgress.value = 0;
        els.question.textContent = "The challenge begins…";
        els.questionCopy.textContent = "Preparing " + requestCount + " questions" + (state.difficulty === "challenge" ? " from the curated challenge bank." : " from available question sources.");
        els.choices.innerHTML = "";
        els.batchLabel.textContent = "Preparing a fresh question batch.";
        renderScoreboard();
        els.question.focus({preventScroll: true});
        els.game.scrollIntoView({block: "start", behavior: "instant"});
        const deadline = setTimeout(() => controller.abort(), 45000);
        try {
          const response = await fetch("api/questions?v=" + encodeURIComponent(CACHE_BUSTER), {
            method: "POST", cache: "no-store", signal: controller.signal,
            headers: {"Content-Type": "application/json", "Cache-Control": "no-store"},
            body: JSON.stringify({count: requestCount, category: state.category || undefined, difficulty: state.difficulty, exclude_questions: buildSeenQuestionPayload(), last_opening: lastOpeningPrompt || undefined})
          });
          if (epoch !== state.gameEpoch) return;
          if (!response.ok) throw new Error("Question API responded " + response.status);
          const payload = await response.json();
          if (epoch !== state.gameEpoch) return;
          state.questions = Array.isArray(payload.questions) ? payload.questions : [];
          if (!state.questions.length) throw new Error("No questions match this topic and difficulty. Try All categories or another difficulty.");
          if (payload.question_memory_reset) {
            // Keep history from other topics; recycling a narrow category
            // must not make every previously served general question fresh.
            const recycledTopics = new Set(state.questions.map((q) => questionSignature(q)[2]));
            saveSeenQuestionSignatures(loadSeenQuestionSignatures().filter((sig) => !recycledTopics.has(sig[2])));
          }
          state.catalogNotice = (payload.reused_count > 0 ? "Fresh questions first; " + payload.reused_count + " older questions recycled after exhausting unseen questions. " : "")
            + (state.questions.length < requestCount ? "Only " + state.questions.length + " of " + requestCount + " unique questions are available. " : "")
            + (payload.opening_repeated ? "No alternative opening question is available for this topic." : "");
          rememberOpening(state.questions[0]);
          rememberQuestionBatch(state.questions);
          if (els.settingsQuestionBank) els.settingsQuestionBank.textContent = payload.cache_size + " cached / " + payload.cache_target_size + " target";
          state.started = true;
          renderQuestion();
        } catch (error) {
          if (epoch !== state.gameEpoch) return;
          renderIdleState();
          els.game.hidden = false;
          setFeedback(error.name === "AbortError" ? "Question loading timed out. Please try again." : "Could not load questions: " + error.message, "bad");
        } finally {
          clearTimeout(deadline);
          if (epoch === state.gameEpoch) {
            state.requestController = null;
            setLoading(false);
          }
        }
      };
      const resetMatch = () => {
        cancelAnswerTimer();
        if (state.requestController) state.requestController.abort();
        state.requestController = null;
        setLoading(false);
        state.players = [];
        state.scores = [];
        state.correctCounts = []; state.wrongCounts = []; state.skippedCounts = []; state.streaks = []; state.bestStreaks = [];
        state.lastMode = {};
        renderIdleState();
        els.game.hidden = true;
        els.setup.hidden = false;
        els.startSolo.focus();
      };
      const checkServerVersion = async () => { els.settingsServerVersion.textContent = "Checking..."; try { const response = await fetch("api/version?v=" + Date.now(), { cache: "no-store", headers: {"Cache-Control": "no-store"} }); if (!response.ok) throw new Error("Version API responded " + response.status); const payload = await response.json(); els.settingsServerVersion.textContent = "v" + payload.version + " / " + payload.cache_buster; els.settingsCacheToken.textContent = payload.cache_buster || CACHE_BUSTER; els.versionPill.textContent = "v" + payload.version; if (els.settingsQuestionBank && Number.isFinite(payload.cache_size)) { els.settingsQuestionBank.textContent = payload.cache_size + " cached / " + payload.cache_target_size + " target"; } } catch (error) { els.settingsServerVersion.textContent = "Check failed: " + error.message; } };
      const hardRefresh = () => { const url = new URL(window.location.href); url.searchParams.set("v", Date.now().toString()); url.searchParams.set("cache", "reload"); window.location.replace(url.toString()); };
      els.settingsToggle.addEventListener("click", () => { els.settingsPanel.classList.toggle("visible"); if (els.settingsPanel.classList.contains("visible")) checkServerVersion(); });
      els.checkVersion.addEventListener("click", checkServerVersion);
      els.hardRefresh.addEventListener("click", hardRefresh);
      els.start.addEventListener("click", () => startMatch());
      els.startSolo.addEventListener("click", () => startMatch({solo: true}));
      els.soloHundred.addEventListener("click", () => startMatch({ soloHundred: true }));
      els.reset.addEventListener("click", resetMatch);
      els.next.addEventListener("click", () => { if (!state.started && state.questions.length) { startMatch(state.lastMode); return; } if (state.started && !state.locked && !els.next.disabled) { if (els.next.textContent === "Skip question") { state.skippedCounts[state.currentPlayerIndex] += 1; state.streaks[state.currentPlayerIndex] = 0; } advanceQuestion(); } });
      roundPresets.forEach(([n,button]) => button.addEventListener("click", () => { els.rounds.value = String(n); renderSoloConfig(); }));
      els.rounds.addEventListener("input", renderSoloConfig);
      els.category.addEventListener("change", renderSoloConfig);
      soloRevealTime.addEventListener("change", renderSoloConfig);
      soloDifficulty.addEventListener("change", renderSoloConfig);
      manualAnswerAdvance.addEventListener("change", renderSoloConfig);
      els.game.addEventListener("keydown", (event) => {
        if (soloDisableShortcuts.checked || els.game.hidden || !state.started || state.loading || state.locked || event.repeat || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
        if (event.target && (["INPUT","TEXTAREA","SELECT"].includes(event.target.tagName) || event.target.isContentEditable)) return;
        if (!/^[1-4]$$/.test(event.key)) return;
        const button = els.choices.querySelectorAll("button")[Number(event.key) - 1];
        if (!button || button.disabled) return;
        event.preventDefault();
        handleAnswer(button.textContent, state.questions[state.currentQuestionIndex], button);
      });
      document.getElementById("solo-defaults").addEventListener("click", () => {
        els.category.value = ""; els.rounds.value = String(DEFAULT_ROUNDS_PER_PLAYER);
        soloDifficulty.value = "challenge"; soloRevealTime.value = "2200";
        manualAnswerAdvance.checked = false; soloHideExplanations.checked = false; soloDisableShortcuts.checked = false;
        renderSoloConfig();
      });
      renderSoloConfig();
      const roomLobby = document.getElementById("room-lobby");
      const roomGame = document.getElementById("room-game");
      const roomStatus = document.getElementById("room-status");
      let roomCode = "";
      let roomHostToken = "";
      let roomPlayerId = "";
      let roomPollTimer = null;
      let roomRevealTimer = null;
      // One snapshot request per room session: the pending slot holds the session
      // generation, so a slow request for an old room never blocks a new one.
      let roomSyncPendingGeneration = -1;
      let roomSessionGeneration = 0;
      let roomPollEpoch = 0;
      let roomFailures = 0;
      let roomReconnecting = false;
      const ROOM_POLL_MS = 1400;
      const ROOM_POLL_MAX_MS = 10000;
      // Healthy cadence is unchanged; consecutive failures back off to a 10 s ceiling.
      const nextRoomPollDelay = (failures) => Math.min(ROOM_POLL_MAX_MS, ROOM_POLL_MS * Math.pow(2, Math.max(0, failures)));
      let roomNetwork = null;
      let roomManualIp = "";
      let renderedRoomQuestion = "";
      let roomReadyStatus = false;
      let roomReadyPending = false;
      let roomRevealAnnouncedKey = "";
      let roomRound = 1; // Which game of a reused room the last snapshot described (#1988).
      let roomReplayPending = false;
      let lastRoomState = ""; // Last snapshot state, so guests can invite while waiting (#1994).
      const roomApi = "api/rooms";
      const safeRoomStore = (storage, key, value) => {
        try { storage.setItem(key, value); return true; }
        catch (_error) { return false; }
      };
      const safeRoomRead = (storage, key) => {
        try { return storage.getItem(key) || ""; }
        catch (_error) { return ""; }
      };
      const safeRoomRemove = (storage, key) => {
        try { storage.removeItem(key); return true; }
        catch (_error) { return false; }
      };
      try {
        const previous = safeRoomRead(localStorage, "superquiz-last-player-name");
        if (previous) document.getElementById("room-player-name").value = previous;
        const hostPrevious = safeRoomRead(localStorage, "superquiz-last-host-name");
        if (hostPrevious) document.getElementById("room-host-name").value = hostPrevious;
      } catch (_error) { /* Room remains playable with storage blocked. */ }
      // One profile name for hosting, joining and appearing to nearby players (#1994).
      const profileEl = document.getElementById("profile-name");
      const playerNameEl = document.getElementById("room-player-name");
      const hostNameEl = document.getElementById("room-host-name");
      const NAME_A = ["Swift", "Bright", "Lucky", "Clever", "Brave", "Jolly", "Quick", "Witty"];
      const NAME_B = ["Otter", "Falcon", "Panda", "Comet", "Badger", "Heron", "Lynx", "Robin"];
      const suggestName = () => NAME_A[Math.floor(Math.random() * NAME_A.length)] + " " + NAME_B[Math.floor(Math.random() * NAME_B.length)] + " " + (10 + Math.floor(Math.random() * 90));
      let profileSuggested = false;
      let profileInitial = safeRoomRead(localStorage, "superquiz-profile-name") || safeRoomRead(localStorage, "superquiz-last-player-name") || (safeRoomRead(localStorage, "superquiz-last-host-name") !== "Host" ? safeRoomRead(localStorage, "superquiz-last-host-name") : "");
      if (!profileInitial) { profileInitial = suggestName(); profileSuggested = true; }
      const renderProfileStatus = () => {
        const name = profileEl.value.trim();
        const status = document.getElementById("profile-status");
        document.getElementById("profile-card").classList.toggle("needs-name", !name);
        status.textContent = name
          ? "You appear to nearby players as " + name + ". Anyone on this Wi-Fi can invite you." + (profileSuggested ? " This is a suggested name; change it any time." : "")
          : "Add a profile name to appear to nearby players and receive invitations.";
      };
      const applyProfile = (value, source) => {
        profileSuggested = false;
        const name = String(value || "");
        if (source !== profileEl) profileEl.value = name;
        if (source !== playerNameEl) playerNameEl.value = name;
        if (source !== hostNameEl) hostNameEl.value = name;
        if (name.trim()) safeRoomStore(localStorage, "superquiz-profile-name", name.trim());
        renderProfileStatus();
      };
      [profileEl, playerNameEl, hostNameEl].forEach((field) => field.addEventListener("input", () => applyProfile(field.value, field)));
      profileEl.value = playerNameEl.value = hostNameEl.value = profileInitial;
      renderProfileStatus();
      const lobbyMessage = (message, bad = false) => {
        const status = document.getElementById("room-lobby-status");
        status.textContent = message;
        status.style.color = bad ? "var(--bad)" : "var(--muted)";
      };
      const isPrivateIpv4 = (value) => {
        const parts = String(value || "").trim().split(".");
        if (parts.length !== 4 || parts.some((part) => !/^[0-9]{1,3}$$/.test(part) || Number(part) > 255 || (part.length > 1 && part[0] === "0"))) return false;
        const [first, second] = parts.map(Number);
        return first === 10 || (first === 172 && second >= 16 && second <= 31) || (first === 192 && second === 168);
      };
      const renderNetworkPreflight = () => {
        const note = document.getElementById("room-preflight-status");
        const network = roomNetwork;
        note.classList.toggle("warning", !network || !network.lan_enabled || !network.lan_address_available);
        note.textContent = !network
          ? "Cannot check the SuperQuiz LAN settings. You can still play locally; check that the server is running."
          : !network.lan_enabled
            ? "Local-only mode. Other devices cannot join until the host restarts SuperQuiz with ACTIFIX_SUPERQUIZ_HOST=0.0.0.0."
            : !network.lan_address_available
              ? "LAN listening is enabled, but no private Wi-Fi IPv4 address was detected. After creating a room, supply this computer's IPv4 address."
              : "LAN address: " + network.host + ":" + network.port + ". Guests need the same Wi-Fi; this does not verify their reachability.";
      };
      const loadRoomNetwork = async () => {
        const button = document.getElementById("room-check-lan");
        const controller = new AbortController();
        const deadline = setTimeout(() => controller.abort(), 6000);
        button.disabled = true;
        button.textContent = "Checking LAN…";
        document.getElementById("room-preflight-status").textContent = "Checking this server's bind address, LAN interface and port…";
        roomNetwork = null;
        try {
          const response = await fetch("api/network", {cache:"no-store", signal:controller.signal});
          if (response.ok) roomNetwork = await response.json();
        } catch (_error) { roomNetwork = null; }
        finally {
          clearTimeout(deadline);
          button.disabled = false;
          button.textContent = "Check LAN setup";
          renderNetworkPreflight();
        }
      };
      const shareableRoomUrl = (room) => {
        if (!roomManualIp) return room.join_url || "";
        if (!isPrivateIpv4(roomManualIp)) return "";
        const prefix = (roomNetwork && roomNetwork.join_path) ||
          (window.location.pathname.endsWith("/") ? window.location.pathname : window.location.pathname + "/");
        const base = room.join_url || ("http://127.0.0.1:" + (roomNetwork ? roomNetwork.port : window.location.port) + prefix + "?room=" + encodeURIComponent(roomCode));
        try { const url = new URL(base); url.hostname = roomManualIp; return url.toString(); }
        catch (_error) { return ""; }
      };
      // Dependency-free QR encoder (byte mode, versions 1-10, ECC L or M) after the
      // public QR Code Model 2 spec. Verified module-for-module against an
      // independent reference implementation in test/test_superquiz_lan_qr.py.
      const superquizQr = (text, level, forcedMask) => {
        const ECC = {L: {fmt: 1, per: [7, 10, 15, 20, 26, 18, 20, 24, 30, 18], blocks: [1, 1, 1, 1, 1, 2, 2, 2, 2, 4]},
                     M: {fmt: 0, per: [10, 16, 26, 18, 24, 16, 18, 22, 22, 26], blocks: [1, 1, 1, 2, 2, 4, 4, 4, 5, 5]}}[level || "M"];
        const bytes = Array.from(new TextEncoder().encode(String(text)));
        const rawModules = (v) => {
          let r = (16 * v + 128) * v + 64;
          if (v >= 2) { const n = Math.floor(v / 7) + 2; r -= (25 * n - 10) * n - 55; if (v >= 7) r -= 36; }
          return r;
        };
        const dataCapacity = (v) => Math.floor(rawModules(v) / 8) - ECC.per[v - 1] * ECC.blocks[v - 1];
        let version = 0;
        for (let v = 1; v <= 10; v++) {
          const countBits = v < 10 ? 8 : 16;
          if (4 + countBits + 8 * bytes.length <= dataCapacity(v) * 8) { version = v; break; }
        }
        if (!version) return null;
        const size = version * 4 + 17;
        // 1. Data bits -> codewords.
        const bits = [];
        const put = (value, count) => { for (let i = count - 1; i >= 0; i--) bits.push((value >>> i) & 1); };
        put(4, 4); put(bytes.length, version < 10 ? 8 : 16); bytes.forEach((b) => put(b, 8));
        const capBits = dataCapacity(version) * 8;
        put(0, Math.min(4, capBits - bits.length));
        while (bits.length % 8) bits.push(0);
        for (let pad = 0xEC; bits.length < capBits; pad ^= 0xEC ^ 0x11) put(pad, 8);
        const data = [];
        for (let i = 0; i < bits.length; i += 8) { let b = 0; for (let j = 0; j < 8; j++) b = (b << 1) | bits[i + j]; data.push(b); }
        // 2. Reed-Solomon error correction per block, then interleave.
        const gfMul = (x, y) => { let z = 0; for (let i = 7; i >= 0; i--) { z = (z << 1) ^ ((z >>> 7) * 0x11D); z ^= ((y >>> i) & 1) * x; } return z; };
        const divisor = (degree) => {
          const result = new Array(degree).fill(0); result[degree - 1] = 1;
          let root = 1;
          for (let i = 0; i < degree; i++) {
            for (let j = 0; j < result.length; j++) { result[j] = gfMul(result[j], root); if (j + 1 < result.length) result[j] ^= result[j + 1]; }
            root = gfMul(root, 0x02);
          }
          return result;
        };
        const remainder = (block, div) => {
          const result = div.map(() => 0);
          block.forEach((b) => { const factor = b ^ result.shift(); result.push(0); div.forEach((coef, i) => { result[i] ^= gfMul(coef, factor); }); });
          return result;
        };
        const numBlocks = ECC.blocks[version - 1], eccLen = ECC.per[version - 1];
        const rawCodewords = Math.floor(rawModules(version) / 8);
        const numShort = numBlocks - (rawCodewords % numBlocks), shortLen = Math.floor(rawCodewords / numBlocks);
        const blocks = [], div = divisor(eccLen);
        for (let i = 0, k = 0; i < numBlocks; i++) {
          const len = shortLen - eccLen + (i < numShort ? 0 : 1);
          const chunk = data.slice(k, k + len); k += len;
          const ecc = remainder(chunk, div);
          if (i < numShort) chunk.push(0);
          blocks.push(chunk.concat(ecc));
        }
        const all = [];
        for (let i = 0; i < blocks[0].length; i++) blocks.forEach((block, j) => { if (i !== shortLen - eccLen || j >= numShort) all.push(block[i]); });
        // 3. Function patterns.
        const modules = Array.from({length: size}, () => new Array(size).fill(false));
        const isFn = Array.from({length: size}, () => new Array(size).fill(false));
        const setFn = (x, y, dark) => { modules[y][x] = dark; isFn[y][x] = true; };
        for (let i = 0; i < size; i++) { setFn(6, i, i % 2 === 0); setFn(i, 6, i % 2 === 0); }
        const finder = (cx, cy) => {
          for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
            const dist = Math.max(Math.abs(dx), Math.abs(dy)), x = cx + dx, y = cy + dy;
            if (x >= 0 && x < size && y >= 0 && y < size) setFn(x, y, dist !== 2 && dist !== 4);
          }
        };
        finder(3, 3); finder(size - 4, 3); finder(3, size - 4);
        const numAlign = version === 1 ? 0 : Math.floor(version / 7) + 2;
        if (numAlign) {
          const step = Math.ceil((version * 4 + 4) / (numAlign * 2 - 2)) * 2;
          const pos = [6];
          for (let p = size - 7; pos.length < numAlign; p -= step) pos.splice(1, 0, p);
          pos.forEach((cx, i) => pos.forEach((cy, j) => {
            if ((i === 0 && j === 0) || (i === 0 && j === numAlign - 1) || (i === numAlign - 1 && j === 0)) return;
            for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) setFn(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
          }));
        }
        const drawFormat = (mask) => {
          const d = (ECC.fmt << 3) | mask; let rem = d;
          for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
          const fb = ((d << 10) | rem) ^ 0x5412, bit = (i) => ((fb >>> i) & 1) !== 0;
          for (let i = 0; i <= 5; i++) setFn(8, i, bit(i));
          setFn(8, 7, bit(6)); setFn(8, 8, bit(7)); setFn(7, 8, bit(8));
          for (let i = 9; i < 15; i++) setFn(14 - i, 8, bit(i));
          for (let i = 0; i < 8; i++) setFn(size - 1 - i, 8, bit(i));
          for (let i = 8; i < 15; i++) setFn(8, size - 15 + i, bit(i));
          setFn(8, size - 8, true);
        };
        drawFormat(0);
        if (version >= 7) {
          let rem = version;
          for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1F25);
          const vb = (version << 12) | rem;
          for (let i = 0; i < 18; i++) {
            const dark = ((vb >>> i) & 1) !== 0, a = size - 11 + (i % 3), b = Math.floor(i / 3);
            setFn(a, b, dark); setFn(b, a, dark);
          }
        }
        // 4. Zigzag data placement.
        let idx = 0;
        for (let right = size - 1; right >= 1; right -= 2) {
          if (right === 6) right = 5;
          for (let vert = 0; vert < size; vert++) for (let j = 0; j < 2; j++) {
            const x = right - j, upward = ((right + 1) & 2) === 0, y = upward ? size - 1 - vert : vert;
            if (!isFn[y][x] && idx < all.length * 8) { modules[y][x] = ((all[idx >>> 3] >>> (7 - (idx & 7))) & 1) !== 0; idx++; }
          }
        }
        // 5. Mask selection by penalty score (or forced for verification).
        const applyMask = (mask) => {
          for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
            const inv = [(x + y) % 2 === 0, y % 2 === 0, x % 3 === 0, (x + y) % 3 === 0, (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
                         x * y % 2 + x * y % 3 === 0, (x * y % 2 + x * y % 3) % 2 === 0, ((x + y) % 2 + x * y % 3) % 2 === 0][mask];
            if (!isFn[y][x] && inv) modules[y][x] = !modules[y][x];
          }
        };
        const penalty = () => {
          let result = 0;
          const runs = (line) => {
            let score = 0, run = 1;
            for (let i = 1; i < line.length; i++) { if (line[i] === line[i - 1]) { run++; if (run === 5) score += 3; else if (run > 5) score++; } else run = 1; }
            return score;
          };
          const finderLike = (line) => {
            let score = 0; const pat = [1, 0, 1, 1, 1, 0, 1];
            for (let i = 0; i + 7 <= line.length; i++) {
              if (pat.every((v, k) => (line[i + k] ? 1 : 0) === v)) {
                const before = Array.from({length: Math.min(4, i)}, (_, k) => line[i - 1 - k]).every((v) => !v);
                const after = i + 7 + 4 <= line.length && [0, 1, 2, 3].every((k) => !line[i + 7 + k]);
                if (before) score += 40; if (after) score += 40;
              }
            }
            return score;
          };
          for (let y = 0; y < size; y++) { result += runs(modules[y]) + finderLike(modules[y]); }
          for (let x = 0; x < size; x++) { const col = modules.map((row) => row[x]); result += runs(col) + finderLike(col); }
          for (let y = 0; y < size - 1; y++) for (let x = 0; x < size - 1; x++) { const c = modules[y][x]; if (c === modules[y][x + 1] && c === modules[y + 1][x] && c === modules[y + 1][x + 1]) result += 3; }
          const dark = modules.reduce((sum, row) => sum + row.filter(Boolean).length, 0), total = size * size;
          result += (Math.ceil(Math.abs(dark * 20 - total * 10) / total) - 1) * 10;
          return result;
        };
        let mask = forcedMask;
        if (typeof mask !== "number" || mask < 0) {
          let best = Infinity;
          for (let m = 0; m < 8; m++) { applyMask(m); drawFormat(m); const p = penalty(); if (p < best) { best = p; mask = m; } applyMask(m); }
        }
        applyMask(mask); drawFormat(mask);
        return {size, version, mask, modules};
      };
      const superquizQrSvg = (text) => {
        const qr = superquizQr(text, "M");
        if (!qr) return "";
        const quiet = 4, dim = qr.size + quiet * 2;
        let path = "";
        qr.modules.forEach((row, y) => row.forEach((dark, x) => { if (dark) path += "M" + (x + quiet) + " " + (y + quiet) + "h1v1h-1z"; }));
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + dim + " " + dim + '" shape-rendering="crispEdges" role="img" aria-label="QR code for the join link"><rect width="100%" height="100%" fill="#fff"/><path d="' + path + '" fill="#000"/></svg>';
      };
      const updateRoomShare = (room) => {
        const url = room.lan_enabled ? shareableRoomUrl(room) : "";
        const field = document.getElementById("room-join-url");
        field.value = url;
        document.getElementById("room-code-display").textContent = roomCode;
        document.getElementById("copy-room-link").disabled = !url;
        // Scannable join code: a guest points their camera instead of typing a code.
        const qrBox = document.getElementById("room-qr");
        const qrMarkup = url ? superquizQrSvg(url) : "";
        qrBox.hidden = !qrMarkup;
        if (qrBox.dataset.url !== url) { qrBox.dataset.url = url; qrBox.innerHTML = qrMarkup; }
        const share = document.getElementById("share-room-link");
        share.hidden = !url || typeof navigator.share !== "function";
        const override = document.getElementById("room-network-override");
        override.hidden = !roomHostToken || !room.lan_enabled;
        const note = document.getElementById("room-network-note");
        note.classList.toggle("warning", !room.lan_enabled || !room.lan_address_available && !roomManualIp);
        note.textContent = !room.lan_enabled
          ? "This SuperQuiz server is bound to localhost. Restart with ACTIFIX_SUPERQUIZ_HOST=0.0.0.0 before inviting another device."
          : roomManualIp
            ? "Using your manually selected Wi-Fi address. Confirm it belongs to this computer; guests must use the same network and TCP port."
            : room.lan_address_available
              ? "The link uses the server's detected Wi-Fi address. This is not a reachability test: check firewall and guest Wi-Fi isolation if joining fails."
              : "The server could not detect a usable LAN address. Enter this computer's private Wi-Fi IPv4 address below (and allow the port through the firewall).";
      };
      const roomRequest = async (path, method = "GET", body = null) => {
        const headers = {"Accept":"application/json"};
        if (body) headers["Content-Type"] = "application/json";
        if (roomHostToken) headers["X-SuperQuiz-Host"] = roomHostToken;
        if (roomPlayerId) headers["X-SuperQuiz-Player"] = roomPlayerId;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), method === "POST" && (!path || path.endsWith("/replay")) ? 45000 : 12000);
        try {
          const response = await fetch(roomApi + path, {
            method, cache: "no-store", headers, signal: controller.signal,
            body: body ? JSON.stringify(body) : undefined
          });
          // `authoritative` means the SuperQuiz server itself answered with a JSON
          // error body; HTML from a proxy, timeouts and network errors are transient.
          let payload = null;
          try { payload = await response.json(); } catch (_error) { payload = null; }
          if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
            const unexpected = new Error("The host returned an unexpected response. Check that SuperQuiz is running.");
            unexpected.status = response.status; unexpected.authoritative = false;
            throw unexpected;
          }
          if (!response.ok) {
            const rejected = new Error(payload.error || "Room request failed (" + response.status + ").");
            rejected.status = response.status; rejected.authoritative = typeof payload.error === "string";
            throw rejected;
          }
          return payload;
        } catch (error) {
          if (error.name === "AbortError") {
            const timedOut = new Error("Connection timed out. Confirm the host and port are reachable on your Wi-Fi.");
            timedOut.status = 0; timedOut.authoritative = false;
            throw timedOut;
          }
          if (error.authoritative === undefined) error.authoritative = false;
          throw error;
        } finally { clearTimeout(timeout); }
      };
      const roomMessage = (message, bad = false) => { roomStatus.textContent = message; roomStatus.style.color = bad ? "var(--bad)" : "var(--muted)"; };
      // Invitation view: one source of truth for the code is the (hidden) #room-code field.
      const setInviteMode = (code) => {
        document.body.classList.toggle("invite-mode", Boolean(code));
        document.getElementById("invite-code").textContent = code || "";
        document.getElementById("wifi-heading").textContent = code ? "Join this SuperQuiz game" : "Play together over Wi-Fi";
      };
      const showRoom = () => {
        setInviteMode("");
        if (window.superquizPresenceEnteredRoom) window.superquizPresenceEnteredRoom();
        roomFailures = 0;
        setRoomReconnecting(false);
        document.getElementById("room-terminal").hidden = true;
        resetRoomReview();
        document.body.classList.add("in-room");
        document.getElementById("wifi-heading").textContent = "SuperQuiz";
        roomLobby.style.display = "none";
        roomGame.classList.add("visible");
        window.scrollTo(0, 0);
      };
      const roomIdentity = () => "";
      // The one safe external-source policy: https links to known hosts only,
      // otherwise a provider homepage or plain text. Used by questions and review.
      const SOURCE_HOSTS = ["en.wikipedia.org", "openlibrary.org", "pokeapi.co", "opentdb.com", "the-trivia-api.com", "jservice.io", "numbersapi.com"];
      const SOURCE_HOMEPAGES = {"OpenTDB":"https://opentdb.com/","TriviaAPI":"https://the-trivia-api.com/docs/","JService":"https://jservice.io/","NumbersAPI":"https://numbersapi.com/","Wikipedia":"https://en.wikipedia.org/","Open Library":"https://openlibrary.org/","PokéAPI":"https://pokeapi.co/"};
      const appendQuestionSource = (container, question) => {
        container.replaceChildren(document.createTextNode("Source: "));
        let safeSourceUrl = "";
        try { const candidate = new URL(question.source_url || ""); if (candidate.protocol === "https:" && SOURCE_HOSTS.includes(candidate.hostname)) safeSourceUrl = candidate.href; } catch (_error) { safeSourceUrl = ""; }
        if (!safeSourceUrl) safeSourceUrl = SOURCE_HOMEPAGES[question.source] || "";
        if (safeSourceUrl) { const link = document.createElement("a"); link.href = safeSourceUrl; link.target = "_blank"; link.rel = "noreferrer"; link.textContent = question.source || "Question source"; container.append(link); }
        else container.append(document.createTextNode(question.source || "Local"));
      };
      // ---- Finished-round answer review (#1987) --------------------------------
      // Fetched on demand from GET /review (never part of polling) and scoped to the
      // room session: a response arriving after Back or a different room is dropped.
      // The panel DOM is static, so routine room updates never reset focus or state.
      const roomReview = {open: false, loading: false, data: null, missedOnly: false, epoch: 0};
      const reviewEl = (id) => document.getElementById(id);
      const REVIEW_BADGES = {correct: "✓ Correct", incorrect: "✕ Missed", unanswered: "– Skipped"};
      const resetRoomReview = () => {
        roomReview.open = false; roomReview.loading = false; roomReview.data = null; roomReview.missedOnly = false;
        roomReview.epoch += 1; // Drops any review response still in flight for an earlier round.
        reviewEl("room-review-section").hidden = true;
        reviewEl("room-review-panel").hidden = true;
        reviewEl("room-review-list").replaceChildren();
        reviewEl("room-review-status").textContent = "";
        reviewEl("room-review-missed").hidden = true;
        reviewEl("room-review-missed").setAttribute("aria-pressed", "false");
        reviewEl("room-review-retry").hidden = true;
        reviewEl("room-review-toggle").setAttribute("aria-expanded", "false");
        reviewEl("room-review-toggle").textContent = "Review answers";
      };
      const syncRoomReviewVisibility = (state, round) => {
        if (state === "finished" && roomReview.data && Number.isInteger(roomReview.data.round) && roomReview.data.round !== round) resetRoomReview();
        if (state === "finished") reviewEl("room-review-section").hidden = false;
        else if (!reviewEl("room-review-section").hidden) resetRoomReview();
      };
      const reviewLine = (label, value) => {
        const line = document.createElement("p");
        const strong = document.createElement("strong");
        strong.textContent = label + " ";
        line.append(strong, document.createTextNode(value));
        return line;
      };
      const buildReviewCard = (card, personal) => {
        const entry = personal && card.entry ? card.entry : null;
        const item = document.createElement("li");
        item.className = "review-card" + (entry ? " " + entry.result : "");
        const head = document.createElement("div");
        head.className = "review-head";
        const number = document.createElement("span");
        number.textContent = "Question " + card.index;
        head.appendChild(number);
        if (entry) {
          const badge = document.createElement("span");
          badge.className = "review-badge";
          badge.textContent = REVIEW_BADGES[entry.result] || entry.result;
          head.appendChild(badge);
        }
        const format = document.createElement("span");
        format.textContent = String(card.format || "").replaceAll("_", " ");
        head.appendChild(format);
        const prompt = document.createElement("p");
        prompt.className = "review-prompt";
        prompt.textContent = card.prompt;
        item.append(head, prompt, reviewLine("Correct answer:", card.correct_answer));
        if (entry) item.appendChild(reviewLine("Your answer:", entry.answer == null ? "No answer given" : entry.answer));
        if (card.explanation) {
          const explanation = document.createElement("p");
          explanation.className = "review-explanation";
          explanation.textContent = card.explanation;
          item.appendChild(explanation);
        }
        if (card.source) {
          const source = document.createElement("p");
          source.className = "review-source";
          appendQuestionSource(source, card);
          item.appendChild(source);
        }
        return item;
      };
      const renderRoomReview = () => {
        const report = roomReview.data;
        const list = reviewEl("room-review-list");
        const status = reviewEl("room-review-status");
        const missedButton = reviewEl("room-review-missed");
        list.replaceChildren();
        const personal = Boolean(report && report.personal);
        missedButton.hidden = !personal;
        missedButton.setAttribute("aria-pressed", String(roomReview.missedOnly));
        missedButton.textContent = roomReview.missedOnly ? "Show all questions" : "Missed only";
        if (!report) return;
        const cards = report.cards.filter((card) => !(personal && roomReview.missedOnly) || (card.entry && card.entry.result !== "correct"));
        if (!cards.length) {
          status.textContent = personal && roomReview.missedOnly
            ? "Perfect round: you answered every question correctly."
            : "There are no questions to review.";
          return;
        }
        const summary = report.summary;
        status.textContent = personal && summary
          ? "You got " + summary.correct + " of " + report.question_count + " right, missed " + summary.incorrect + " and skipped " + summary.unanswered + "."
          : "Questions and correct answers. Join the game as a player to see your own entries.";
        cards.forEach((card) => list.appendChild(buildReviewCard(card, personal)));
      };
      const loadRoomReview = async () => {
        if (roomReview.loading || !roomCode) return;
        const generation = roomSessionGeneration;
        const code = roomCode;
        const epoch = roomReview.epoch;
        const current = () => generation === roomSessionGeneration && code === roomCode && epoch === roomReview.epoch;
        roomReview.loading = true;
        reviewEl("room-review-retry").hidden = true;
        reviewEl("room-review-status").textContent = "Loading your answers…";
        try {
          const report = await roomRequest("/" + code + "/review");
          if (!current()) return;
          if (!report || !Array.isArray(report.cards)) throw new Error("The host returned an unexpected response.");
          roomReview.data = report;
          renderRoomReview();
        } catch (error) {
          if (!current()) return;
          reviewEl("room-review-status").textContent = "Could not load the review: " + error.message;
          reviewEl("room-review-retry").hidden = false;
        } finally { if (current()) roomReview.loading = false; }
      };
      reviewEl("room-review-toggle").addEventListener("click", () => {
        const toggle = reviewEl("room-review-toggle");
        roomReview.open = !roomReview.open;
        reviewEl("room-review-panel").hidden = !roomReview.open;
        toggle.setAttribute("aria-expanded", String(roomReview.open));"""
