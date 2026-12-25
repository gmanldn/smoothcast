"""SuperQuiz page, second half of the script (#9442). One slice of ``superquiz_page.HTML``; split only to keep modules small.

Ported from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later).
"""
from __future__ import annotations

PART = r"""        toggle.textContent = roomReview.open ? "Hide review" : "Review answers";
        if (roomReview.open && !roomReview.data) loadRoomReview();
      });
      reviewEl("room-review-missed").addEventListener("click", () => { roomReview.missedOnly = !roomReview.missedOnly; renderRoomReview(); });
      reviewEl("room-review-retry").addEventListener("click", loadRoomReview);
      // ---- Play again (#1988): host-only rematch in the same room ----------------
      const syncRoomReplay = (state) => {
        const show = Boolean(roomHostToken) && state === "finished";
        document.getElementById("room-replay-section").hidden = !show;
        if (!show && !roomReplayPending) {
          document.getElementById("room-replay").textContent = "Play again";
          document.getElementById("room-replay-status").textContent = "";
        }
      };
      const renderRoom = (room) => {
        lastRoomState = room.state;
        roomRound = Number.isInteger(room.round) ? room.round : 1;
        syncRoomReviewVisibility(room.state, roomRound);
        syncRoomReplay(room.state);
        document.getElementById("room-heading").textContent = "Room " + roomCode;
        document.getElementById("room-progress").textContent = room.state === "playing"
          ? "Question " + (room.question_index + 1) + " of " + room.question_count
          : room.state === "finished" ? "Final scores"
          : (room.ready_count || 0) + " / " + room.players.length + " ready";
        const roster = document.getElementById("room-roster"); roster.replaceChildren();
        roster.classList.toggle("results", room.state === "finished");
        if (room.state !== "finished") room.players.forEach((player) => {
          const item = document.createElement("div");
          item.className = "room-player";
          const name = document.createElement("strong");
          name.textContent = player.name + (player.id === roomPlayerId ? " (you)" : "");
          const detail = document.createElement("span");
          detail.textContent = " · " + player.score + " pts" +
            (room.state === "playing" && !room.revealed ? (player.answered ? " · answered" : " · thinking") : "");
          item.append(name, detail);
          if (room.state === "waiting") {
            const status = document.createElement("span");
            status.className = player.ready ? "ready-mark yes" : "ready-mark";
            status.textContent = player.ready ? "✓ Ready" : "Not ready";
            item.appendChild(status);
            if (roomHostToken && player.id && !player.is_host_player && player.id !== roomPlayerId) {
              const remove = document.createElement("button");
              remove.type = "button"; remove.className = "secondary-btn remove-player";
              remove.textContent = "Remove";
              remove.setAttribute("aria-label", "Remove " + player.name + " from the room");
              remove.disabled = roomReconnecting;
              remove.addEventListener("click", () => {
                remove.disabled = true;
                runRoomAction("/" + roomCode + "/remove", {host_token: roomHostToken, player_id: player.id});
              });
              item.appendChild(remove);
            }
          }
          roster.appendChild(item);
        });
        const hostCard = document.getElementById("host-share-card"); hostCard.hidden = !roomHostToken || room.state !== "waiting";
        if (!hostCard.hidden) updateRoomShare(room);
        const start = document.getElementById("start-room");
        start.hidden = !roomHostToken || room.state !== "waiting";
        start.disabled = room.players.length === 0;
        const readyCount = Number(room.ready_count) || 0;
        const missing = Math.max(0, room.players.length - readyCount);
        const readinessText = missing ? missing + " player" + (missing === 1 ? "" : "s") + " not ready yet. You can still start when you choose." : "Everyone is ready. Let's play!";
        document.getElementById("room-ready-summary").textContent = readinessText;
        const me = room.players.find((player) => player.id === roomPlayerId);
        const readyCard = document.getElementById("room-ready-card");
        readyCard.hidden = room.state !== "waiting" || Boolean(roomHostToken) || !me;
        roomReadyStatus = Boolean(me && me.ready);
        document.getElementById("room-ready-heading").textContent = roomReadyStatus ? "You're ready ✓" : "Ready when you are";
        document.getElementById("room-ready-description").textContent = roomReadyStatus
          ? "The host can see you're ready. You can change this until the game starts."
          : "Let the host know you're here and ready to play.";
        const readyButton = document.getElementById("room-ready-toggle");
        readyButton.textContent = roomReadyStatus ? "I'm not ready" : "I'm ready";
        readyButton.className = roomReadyStatus ? "secondary-btn" : "primary-btn";
        readyButton.disabled = roomReadyPending;
        const card = document.getElementById("room-question-card"); card.hidden = room.state !== "playing";
        document.getElementById("room-host-actions").hidden = !roomHostToken || room.state !== "playing";
        document.getElementById("room-end-section").hidden = !roomHostToken;
        // Nudge the host once everyone has locked in; reveal stays a host choice.
        const revealButton = document.getElementById("reveal-room-answer");
        revealButton.classList.toggle("primary-btn", room.all_answered === true);
        revealButton.classList.toggle("secondary-btn", room.all_answered !== true);
        revealButton.textContent = room.all_answered === true ? "Everyone answered — Reveal" : "Reveal answer";
        if (roomRevealTimer) { clearInterval(roomRevealTimer); roomRevealTimer = null; }
        const revealPanel = document.getElementById("room-answer-reveal");
        revealPanel.classList.toggle("visible", room.state === "playing" && room.revealed);
        if (room.state === "waiting") {
          roomMessage(roomHostToken
            ? "Invite players using the link, then start when everyone is ready."
            : roomReadyStatus ? "You're marked ready. Waiting for the host to start." : "Connected. Tap I'm ready when you're set.");
          return;
        }
        if (room.state === "finished") {
          const standings = [...room.players].sort((a, b) => b.score - a.score);
          const leaders = standings.filter(player => player.score === standings[0].score);
          let place = 0;
          standings.forEach((player, index) => {
            if (!index || player.score !== standings[index - 1].score) place = index + 1;
            const row = document.createElement("div");
            row.className = place === 1 ? "result-row leader" : "result-row";
            const rank = document.createElement("span");
            rank.textContent = "#" + place;
            const name = document.createElement("strong");
            name.textContent = player.name + (player.id === roomPlayerId ? " (you)" : "");
            const score = document.createElement("span");
            score.textContent = player.score + " / " + room.question_count;
            row.append(rank, name, score);
            roster.appendChild(row);
          });
          const names = leaders.map(player => player.name).join(", ");
          document.getElementById("room-heading").textContent = standings.length < 2 ? "Your final score" :
            leaders.length === 1 ? names + " wins!" : "Shared first place";
          roomMessage(leaders.length > 1 ? names + " tied for first." : "Round complete.");
          card.hidden = true;
          return;
        }
        const question = room.question;
        if (!question) return;
        document.getElementById("room-question-meta").textContent = (question.category || "General") + " · " + (question.difficulty || "medium") + " · " + question.type.replaceAll("_", " ");
        document.getElementById("room-question-text").textContent = question.question;
        appendQuestionSource(document.getElementById("room-question-source"), question);
        const choices = document.getElementById("room-answer-options");
        const questionKey = roomCode + ":" + roomRound + ":" + room.question_index;
        if (renderedRoomQuestion !== questionKey) {
          renderedRoomQuestion = questionKey;
          document.getElementById("room-answer-text").value = "";
          choices.replaceChildren();
          choices.dataset.renderKey = "";
        }
        const answerStatus = document.getElementById("room-answer-status");
        const myPlayer = room.players.find((player) => player.id === roomPlayerId);
        const alreadyAnswered = Boolean(myPlayer && myPlayer.answered);
        const answer = (value) => runRoomAction("/" + roomCode + "/answer", {player_id: roomPlayerId, answer: value, question_index: room.question_index, round: roomRound});
        const hostOnly = Boolean(roomHostToken && !roomPlayerId);
        document.getElementById("room-short-answer").hidden = question.type !== "short_answer" || room.revealed || alreadyAnswered || hostOnly;
        const answerField = document.getElementById("room-answer-text");
        const submitAnswer = document.getElementById("submit-room-answer");
        const updateSubmit = () => { submitAnswer.disabled = !answerField.value.trim(); };
        answerField.oninput = updateSubmit;
        updateSubmit();
        document.getElementById("room-short-answer").onsubmit = (event) => {
          event.preventDefault();
          if (answerField.value.trim()) answer(answerField.value.trim());
        };
        if (question.type === "short_answer") { document.getElementById("room-answer-text").disabled = room.revealed || alreadyAnswered || hostOnly; }
        else {
          const options = question.type === "true_false" ? ["True", "False"] : (question.options || question.incorrect_answers || []);
          const renderKey = JSON.stringify([roomCode, roomRound, room.question_index, room.revealed, alreadyAnswered, hostOnly, options]);
          if (choices.dataset.renderKey !== renderKey) {
            choices.replaceChildren();
            choices.dataset.renderKey = renderKey;
          options.forEach((choice) => {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "answer-btn";
            button.textContent = choice;
            button.disabled = room.revealed || alreadyAnswered || hostOnly;
            if (room.revealed && String(choice) === String(question.answer)) button.classList.add("correct");
            else if (room.revealed && myPlayer && String(choice) === String(myPlayer.answer)) button.classList.add("wrong");
            button.addEventListener("click", () => answer(choice));
            choices.appendChild(button);
          });
          }
        }
        const remainingMs = Math.max(0, Number(room.reveal_remaining_ms) || 0);
        const answeredCount = Number.isInteger(room.answered_count)
          ? room.answered_count : room.players.filter((player) => player.answered).length;
        answerStatus.textContent = room.revealed ? "Scores updated. See the correct answer below."
          : alreadyAnswered ? "Answer locked in. Waiting for the reveal."
          : roomHostToken ? (room.all_answered === true ? "Everyone has answered. Reveal when ready." : answeredCount + " of " + room.players.length + " players answered. Reveal when ready.")
          : question.type === "short_answer" ? "Type your answer and press Enter to lock it in."
          : "Choose an answer to lock it in. You can only answer once.";
        if (room.revealed) {
          const correct = document.getElementById("room-correct-answer");
          const detail = document.getElementById("room-answer-detail");
          const verdict = document.getElementById("room-answer-verdict");
          const text = String(question.answer || "");
          if (correct.textContent !== text) correct.textContent = text;
          if (myPlayer && myPlayer.answer != null) {
            verdict.textContent = myPlayer.correct === true ? "✓ You got it! +1 point" : "✕ Not quite this time";
            verdict.classList.toggle("missed", myPlayer.correct !== true);
          } else {
            verdict.textContent = "Answer revealed";
            verdict.classList.remove("missed");
          }
          const note = (question.explanation ? String(question.explanation) + " " : "") +
            (myPlayer && myPlayer.answer != null ? "Your answer: " + myPlayer.answer + "." : "");
          if (detail.textContent !== note) detail.textContent = note;
          const revealedQuestion = roomCode + ":" + roomRound + ":" + room.question_index;
          if (roomRevealAnnouncedKey !== revealedQuestion) {
            roomRevealAnnouncedKey = revealedQuestion;
            document.getElementById("room-reveal-announcement").textContent =
              "Correct answer: " + text + ". " + verdict.textContent;
            if (window.innerWidth <= 760 && typeof revealPanel.scrollIntoView === "function") {
              const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
              revealPanel.scrollIntoView({behavior: reduceMotion ? "auto" : "smooth", block: "nearest"});
            }
          }
          const totalMs = Math.max(3000, 1000 * Number(room.reveal_seconds || 3));
          const noteElement = document.getElementById("room-answer-read-time");
          const progress = document.getElementById("room-reveal-progress-fill");
          const displayRemaining = (ms) => {
            progress.style.width = (100 * Math.max(0, ms) / totalMs) + "%";
            noteElement.textContent = ms > 0
              ? "Read the answer • " + Math.ceil(ms / 1000) + " seconds remaining"
              : "Answer ready — the host can move on.";
          };
          displayRemaining(remainingMs);
          if (remainingMs > 0) {
            const countdownStarted = performance.now();
            roomRevealTimer = setInterval(() => {
              const left = Math.max(0, remainingMs - (performance.now() - countdownStarted));
              displayRemaining(left);
              if (left <= 0) {
                clearInterval(roomRevealTimer);
                roomRevealTimer = null;
                if (roomHostToken) syncRoom();
              }
            }, 200);
          }
        } else {
          document.getElementById("room-reveal-announcement").textContent = "";
        }
        document.getElementById("reveal-room-answer").disabled = room.revealed;
        const next = document.getElementById("next-room-question");
        next.disabled = !room.revealed || remainingMs > 0;
        next.textContent = room.revealed && remainingMs > 0 ? "Read the answer…"
          : room.question_index + 1 === room.question_count ? "Show final scores" : "Next question";
        // The countdown interval above refreshes the host at expiry.
        // Do not replace its handle with a second timer and leak intervals.
        if (!room.revealed && !roomHostToken && !alreadyAnswered) roomMessage("Your turn — lock in your answer.");
        else if (room.revealed) roomMessage("Correct answer shown. Take a moment to read it.");
        else roomMessage(answeredCount + " of " + room.players.length + " players answered.");
      };
      // ---- Connection recovery (#1986) ------------------------------------------
      // Transient failures keep the screen and draft and pause actions; only an
      // authoritative JSON 404 (room gone) or 403 (membership rejected) ends the
      // session. A failed POST is never replayed: the next snapshot is the truth.
      const roomConnectionEl = document.getElementById("room-connection");
      const roomTerminalEl = document.getElementById("room-terminal");
      const STALE_ACTION_SELECTOR = "#room-answer-options button, #submit-room-answer, #room-host-actions button, #start-room, #room-ready-toggle, #room-leave, #end-room, .remove-player, #room-replay";
      const setRoomReconnecting = (on) => {
        if (on === roomReconnecting) return;
        roomReconnecting = on;
        roomGame.classList.toggle("reconnecting", on);
        roomConnectionEl.hidden = !on;
        // Written once per outage so the polite live region announces it once.
        roomConnectionEl.textContent = on
          ? "Reconnecting to the host… Your typed answer is kept and game actions are paused until the connection returns."
          : "";
        if (on) roomGame.querySelectorAll(STALE_ACTION_SELECTOR).forEach((element) => { element.disabled = true; });
      };
      const roomActionBlocked = () => !roomCode || roomReconnecting;
      const validRoomSnapshot = (value) => {
        if (!value || typeof value !== "object" || typeof value.state !== "string" || !Array.isArray(value.players)) {
          const malformed = new Error("The host returned an unexpected response.");
          malformed.authoritative = false;
          throw malformed;
        }
        return value;
      };
      const stopRoomPolling = () => {
        roomPollEpoch += 1; // Invalidates any loop that is mid-request.
        if (roomPollTimer) { clearTimeout(roomPollTimer); roomPollTimer = null; }
      };
      const showRoomTerminal = (kind, code) => {
        const expired = kind === "expired";
        document.getElementById("room-terminal-heading").textContent = expired ? "This room has ended" : "You're no longer in this room";
        document.getElementById("room-terminal-message").textContent = expired
          ? "Room " + code + " expired or the host restarted SuperQuiz, so the game is gone. Ask the host to create a new room."
          : "The host no longer recognises this device in room " + code + ". Your saved session for it was cleared. If the game has not started you can rejoin with your name.";
        roomTerminalEl.dataset.code = code;
        document.getElementById("room-terminal-rejoin").hidden = expired;
        ["room-question-card", "host-share-card", "room-ready-card", "room-host-actions", "room-replay-section"].forEach((id) => { document.getElementById(id).hidden = true; });
        document.getElementById("room-roster").replaceChildren();
        document.getElementById("room-heading").textContent = "Room " + code;
        document.getElementById("room-progress").textContent = "Disconnected";
        roomMessage("");
        roomTerminalEl.hidden = false;
        (expired ? document.getElementById("room-terminal-back") : document.getElementById("room-terminal-rejoin")).focus();
      };
      const endRoomSession = (kind, code) => {
        stopRoomPolling();
        if (roomRevealTimer) { clearInterval(roomRevealTimer); roomRevealTimer = null; }
        roomSessionGeneration += 1; // Late callbacks from this session are now ignored.
        // Remove only this room's credentials; the remembered display names stay.
        safeRoomRemove(localStorage, "superquiz-player-" + code);
        safeRoomRemove(sessionStorage, "superquiz-host-" + code);
        safeRoomRemove(sessionStorage, "superquiz-manual-ip-" + code);
        roomCode = ""; roomHostToken = ""; roomPlayerId = "";
        renderedRoomQuestion = "";
        roomFailures = 0;
        setRoomReconnecting(false);
        roomRound = 1; roomReplayPending = false;
        resetRoomReview();
        showRoomTerminal(kind, code);
      };
      const handleSyncFailure = (error, code) => {
        const status = Number(error && error.status) || 0;
        if (error && error.authoritative === true && (status === 404 || status === 403)) {
          endRoomSession(status === 404 ? "expired" : "rejected", code);
          return;
        }
        roomFailures += 1;
        setRoomReconnecting(true);
      };
      const syncRoom = async () => {
        if (!roomCode || roomSyncPendingGeneration === roomSessionGeneration) return;
        const generation = roomSessionGeneration;
        const code = roomCode;
        roomSyncPendingGeneration = generation;
        try {
          let snapshot;
          try { snapshot = validRoomSnapshot(await roomRequest("/" + code + roomIdentity())); }
          catch (error) {
            if (generation === roomSessionGeneration && code === roomCode) handleSyncFailure(error, code);
            return;
          }
          if (generation !== roomSessionGeneration || code !== roomCode) return;
          roomFailures = 0;
          // The snapshot decides what the screen shows: buttons disabled during the
          // outage are rebuilt, and actions return only after this render.
          if (roomReconnecting) document.getElementById("room-answer-options").dataset.renderKey = "";
          try { renderRoom(snapshot); } finally { setRoomReconnecting(false); }
        } finally { if (roomSyncPendingGeneration === generation) roomSyncPendingGeneration = -1; }
      };
      const pollRoom = async (epoch) => {
        if (epoch !== roomPollEpoch || !roomCode) return;
        await syncRoom();
        if (epoch !== roomPollEpoch || !roomCode) return;
        roomPollTimer = setTimeout(() => pollRoom(epoch), nextRoomPollDelay(roomFailures));
      };
      const beginRoomPolling = () => { stopRoomPolling(); pollRoom(roomPollEpoch); };
      const resyncRoomNow = () => { if (roomCode) beginRoomPolling(); };
      window.addEventListener("online", resyncRoomNow);
      document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") resyncRoomNow(); });
      // Sends one room action. Never retries: on a lost response the next snapshot
      // shows whether the host accepted it (for example a locked answer).
      const runRoomAction = (path, body) => {
        if (roomActionBlocked()) return Promise.resolve();
        const generation = roomSessionGeneration;
        return roomRequest(path, "POST", body).then(() => syncRoom()).catch((error) => {
          if (generation !== roomSessionGeneration) return;
          if (error && error.authoritative === false) {
            roomMessage("The host did not confirm that action. Checking the room; nothing was sent again.", true);
            syncRoom();
          } else roomMessage(error.message, true);
        });
      };
      document.getElementById("host-room").addEventListener("click", async () => {
        const formats = Array.from(document.querySelectorAll('input[name="room-format"]:checked')).map((input) => input.value);
        if (!formats.length) { lobbyMessage("Choose at least one answer format.", true); return; }
        const hostName = document.getElementById("room-host-name").value.trim();
        if (!hostName) { lobbyMessage("Add your profile name at the top to host.", true); profileEl.focus(); return; }
        const count = Math.max(3, Math.min(30, Number(document.getElementById("room-question-count").value) || 12));
        const button = document.getElementById("host-room");
        button.disabled = true;
        button.textContent = "Creating room…";
        lobbyMessage("Preparing your quiz and checking the Wi-Fi address…");
        try {
          await loadRoomNetwork();
          const reveal_seconds = Number(document.getElementById("room-reveal-seconds").value) || 5;
          const listed = document.getElementById("room-listed").checked;
          const room = await roomRequest("", "POST", {count, category: document.getElementById("room-category").value, formats, host_name: hostName, reveal_seconds, listed});
          roomSessionGeneration += 1;
          roomCode = room.code; roomHostToken = room.host_token; roomPlayerId = room.host_player_id;
          roomManualIp = "";
          safeRoomStore(sessionStorage, "superquiz-host-" + roomCode, roomHostToken);
          safeRoomStore(localStorage, "superquiz-player-" + roomCode, roomPlayerId);
          safeRoomStore(localStorage, "superquiz-last-host-name", hostName);
          const url = new URL(window.location.href);
          url.searchParams.set("room", roomCode);
          window.history.replaceState({}, "", url);
          lobbyMessage("");
          showRoom();
          updateRoomShare(room);
          beginRoomPolling();
          for (const targetId of pendingInviteIds.splice(0)) {
            try { await roomRequest("/" + roomCode + "/invite", "POST", {host_token: roomHostToken, target_id: targetId}); }
            catch (_error) { roomMessage("Room ready, but that invitation could not be sent. Use Invite below.", true); }
          }
        } catch (error) { pendingInviteIds = []; lobbyMessage("Could not create a room: " + error.message, true); }
        finally { button.disabled = false; button.textContent = "Create a room"; }
      });
      const codeField = document.getElementById("room-code");
      codeField.addEventListener("input", () => { codeField.value = codeField.value.toUpperCase().replace(/[^A-HJ-NP-Z2-9]/g, "").slice(0, 6); });
      let joinPending = false;
      // Open-room discovery (#1991): polled only while idle in the lobby view.
      const openRoomsBox = document.getElementById("open-rooms");
      const openRoomsList = document.getElementById("open-rooms-list");
      let openRoomsTimer = null;
      let openRoomsEpoch = 0;
      const renderOpenRooms = (rooms) => {
        openRoomsList.replaceChildren();
        openRoomsBox.hidden = !rooms.length;
        rooms.forEach((entry) => {
          const button = document.createElement("button");
          button.type = "button"; button.className = "secondary-btn open-room"; button.setAttribute("role", "listitem");
          const label = document.createElement("span");
          label.textContent = entry.host_name + "'s room · " + entry.code;
          const meta = document.createElement("small");
          meta.textContent = entry.player_count + "/" + entry.max_players + " players · " + entry.question_count + " questions" + (entry.category ? " · " + entry.category : "");
          button.append(label, meta);
          button.addEventListener("click", () => {
            codeField.value = entry.code;
            document.getElementById("room-player-name").focus();
          });
          openRoomsList.appendChild(button);
        });
      };
      // Other SuperQuiz servers heard on the LAN (#1995): a link per server.
      const renderLanServers = (servers) => {
        const box = document.getElementById("lan-servers"), list = document.getElementById("lan-servers-list");
        list.replaceChildren(); box.hidden = !servers.length;
        servers.forEach((server) => {
          let url;
          try { url = new URL(server.url); } catch (_error) { return; }
          if (url.protocol !== "http:") return;
          const link = document.createElement("a");
          link.className = "secondary-btn open-room"; link.href = url.href; link.setAttribute("role", "listitem");
          link.rel = "noopener";
          const label = document.createElement("span"); label.textContent = url.host;
          const meta = document.createElement("small"); meta.textContent = server.open_rooms + " open room" + (server.open_rooms === 1 ? "" : "s");
          link.append(label, meta); list.appendChild(link);
        });
      };
      const refreshLanServers = async (epoch) => {
        try {
          const data = await presenceRequest("", "GET", null, "/lan");
          if (epoch === openRoomsEpoch && !roomCode && Array.isArray(data.servers)) renderLanServers(data.servers);
        } catch (_error) { renderLanServers([]); }
      };
      const stopOpenRooms = () => { openRoomsEpoch += 1; if (openRoomsTimer) { clearTimeout(openRoomsTimer); openRoomsTimer = null; } };
      const pollOpenRooms = async (epoch) => {
        if (epoch !== openRoomsEpoch) return;
        if (!roomCode && document.visibilityState === "visible") {
          try {
            const data = await roomRequest("");
            if (epoch === openRoomsEpoch && !roomCode && Array.isArray(data.rooms)) renderOpenRooms(data.rooms);
            refreshLanServers(epoch);
          } catch (_error) { if (epoch === openRoomsEpoch) renderOpenRooms([]); }
        }
        if (epoch === openRoomsEpoch) openRoomsTimer = setTimeout(() => pollOpenRooms(epoch), 5000);
      };
      const startOpenRooms = () => { stopOpenRooms(); pollOpenRooms(openRoomsEpoch); };
      startOpenRooms();
      // Nearby players + invitations (#1992). Heartbeat only while idle on the
      // landing page; hosts only list (they are in a room and not invitable).
      const nameFieldEl = playerNameEl;
      let presenceSecret = safeRoomRead(sessionStorage, "superquiz-presence") || "";
      let presenceId = "", presenceInvites = [], nearbyPlayers = [], presenceTimer = null, presenceEpoch = 0;
      const presenceName = () => (profileEl.value || "").trim();
      const presenceRequest = async (path, method, body, base) => {
        const headers = {"Accept": "application/json"};
        if (body) headers["Content-Type"] = "application/json";
        if (presenceSecret) headers["X-SuperQuiz-Presence"] = presenceSecret;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        try {
          const response = await fetch(roomApi.replace("/rooms", base || "/presence") + path, {method, cache: "no-store", headers, signal: controller.signal, body: body ? JSON.stringify(body) : undefined});
          const payload = await response.json();
          if (!response.ok) throw new Error(payload && payload.error ? payload.error : "Request failed");
          return payload;
        } finally { clearTimeout(timeout); }
      };
      let pendingInviteIds = [];
      const renderNearby = () => {
        const others = nearbyPlayers.filter((player) => player.id !== presenceId);
        const draw = (boxId, listId, mode) => {
          const box = document.getElementById(boxId), list = document.getElementById(listId);
          list.replaceChildren();
          document.getElementById(boxId + "-heading").textContent = "Players on your LAN (" + others.length + ")";
          document.getElementById(boxId + "-empty").hidden = others.length > 0;
          others.forEach((player) => {
            const chip = document.createElement("span");
            chip.className = "nearby-chip"; chip.setAttribute("role", "listitem");
            const label = document.createElement("span"); label.textContent = player.name;
            chip.appendChild(label);
            const action = document.createElement("button");
            action.type = "button"; action.className = "secondary-btn";
            if (mode === "first") {
              // Invite-first: start a game from the current setup and invite them in one tap.
              action.textContent = "Invite to a game";
              action.setAttribute("aria-label", "Create a room and invite " + player.name);
              action.addEventListener("click", () => {
                pendingInviteIds = [player.id];
                action.disabled = true;
                document.getElementById("host-room").click();
              });
            } else {
              action.textContent = "Invite";
              action.setAttribute("aria-label", "Invite " + player.name);
              action.addEventListener("click", async () => {
                action.disabled = true;
                try {
                  await roomRequest("/" + roomCode + "/invite", "POST", {host_token: roomHostToken, target_id: player.id});
                  action.textContent = "Invited ✓";
                } catch (error) { action.disabled = false; roomMessage("Could not invite " + player.name + ": " + error.message, true); }
              });
            }
            chip.appendChild(action);
            list.appendChild(chip);
          });
        };
        draw("nearby-lobby", "nearby-lobby-list", "first");
        draw("nearby-host", "nearby-host-list", "room");
        draw("nearby-guest", "nearby-guest-list", "room");
      };
      const renderInvites = () => {
        const banner = document.getElementById("presence-invites");
        banner.replaceChildren();
        banner.hidden = !presenceInvites.length || Boolean(roomCode);
        presenceInvites.forEach((invite) => {
          const row = document.createElement("div"); row.className = "invite-row";
          const text = document.createElement("span");
          text.textContent = invite.host_name + " invited you to room " + invite.code;
          const join = document.createElement("button"); join.type = "button"; join.className = "primary-btn"; join.textContent = "Join";
          join.addEventListener("click", () => {
            codeField.value = invite.code;
            if (!nameFieldEl.value.trim() && presenceName()) nameFieldEl.value = presenceName();
            presenceDismiss.push(invite.code);
            presenceInvites = presenceInvites.filter((item) => item.code !== invite.code);
            renderInvites();
            joinNow();
          });
          const no = document.createElement("button"); no.type = "button"; no.className = "secondary-btn"; no.textContent = "Not now";
          no.addEventListener("click", () => { presenceDismiss.push(invite.code); presenceInvites = presenceInvites.filter((item) => item.code !== invite.code); renderInvites(); });
          row.append(text, join, no);
          banner.appendChild(row);
        });
      };
      let presenceDismiss = [];
      // A new invitation gets a vibration, a short beep and a title marker, since
      // a phone may be on the table rather than in hand. All best effort.
      const baseTitle = document.title;
      const notifyInvite = (invite) => {
        try { if (navigator.vibrate) navigator.vibrate([180, 90, 180]); } catch (_error) { /* optional */ }
        try {
          const Ctx = window.AudioContext || window.webkitAudioContext;
          if (Ctx) {
            const ctx = new Ctx(), osc = ctx.createOscillator(), gain = ctx.createGain();
            osc.frequency.value = 880; gain.gain.value = 0.05;
            osc.connect(gain); gain.connect(ctx.destination); osc.start(); osc.stop(ctx.currentTime + 0.18);
            osc.onended = () => ctx.close();
          }
        } catch (_error) { /* optional */ }
        document.title = "Invite from " + invite.host_name + " · " + baseTitle;
        setTimeout(() => { document.title = baseTitle; }, 8000);
      };
      const pollPresence = async (epoch) => {
        if (epoch !== presenceEpoch) return;
        if (document.visibilityState === "visible") {
          try {
            if (!roomCode && presenceName()) {
              const beat = await presenceRequest("", "POST", {name: presenceName(), dismiss: presenceDismiss.splice(0)});
              if (beat.secret) { presenceSecret = beat.secret; safeRoomStore(sessionStorage, "superquiz-presence", presenceSecret); }
              presenceId = beat.id;
              const fresh = (beat.invites || []).filter((invite) => !presenceInvites.some((known) => known.code === invite.code));
              presenceInvites = beat.invites || [];
              if (fresh.length) notifyInvite(fresh[0]);
              renderInvites();
            }
            if (!roomCode || roomHostToken || (roomPlayerId && lastRoomState === "waiting")) {
              const data = await presenceRequest("", "GET");
              nearbyPlayers = Array.isArray(data.players) ? data.players : [];
              renderNearby();
            }
          } catch (_error) { nearbyPlayers = []; renderNearby(); }
        }
        if (epoch === presenceEpoch) presenceTimer = setTimeout(() => pollPresence(epoch), 3000);
      };
      // Entering a room removes you from the nearby list; the loop keeps running
      // so hosts can list players and an ended session resumes presence by itself.
      window.superquizPresenceEnteredRoom = () => {
        if (presenceSecret) presenceRequest("/leave", "POST", {}).catch(() => {});
        presenceInvites = []; renderInvites();
      };
      pollPresence(presenceEpoch);
      const joinNow = async () => {
        if (joinPending) return; // Enter + click or key repeat must send exactly one request.
        const code = codeField.value.trim().toUpperCase();
        const name = document.getElementById("room-player-name").value.trim();
        if (!/^[A-HJ-NP-Z2-9]{6}$$/.test(code)) { lobbyMessage("Enter the six-character code shown on the host screen.", true); codeField.focus(); return; }
        if (!name) { lobbyMessage("Add your profile name at the top to join.", true); (profileEl.offsetParent ? profileEl : document.getElementById("room-player-name")).focus(); return; }
        const button = document.getElementById("join-room");
        joinPending = true;
        button.disabled = true; button.textContent = "Joining…";
        lobbyMessage("Connecting to room " + code + "…");
        try {
          const player = await roomRequest("/" + code + "/join", "POST", {name});
          roomSessionGeneration += 1;
          roomCode = code; roomHostToken = ""; roomPlayerId = player.player_id;
          safeRoomStore(localStorage, "superquiz-player-" + roomCode, roomPlayerId);
          safeRoomStore(localStorage, "superquiz-last-player-name", name);
          const url = new URL(window.location.href);
          url.searchParams.set("room", roomCode);
          window.history.replaceState({}, "", url);
          lobbyMessage("");
          showRoom();
          beginRoomPolling();
        } catch (error) { lobbyMessage(error.message + " Check the code, host and Wi-Fi connection.", true); }
        finally { joinPending = false; button.disabled = false; button.textContent = "Join game"; }
      };
      document.getElementById("room-replay").addEventListener("click", async () => {
        if (!roomCode || !roomHostToken || roomReplayPending || roomActionBlocked()) return;
        roomReplayPending = true; // Single flight: a double click sends one request.
        const generation = roomSessionGeneration;
        const code = roomCode;
        const button = document.getElementById("room-replay");
        const status = document.getElementById("room-replay-status");
        button.disabled = true;
        button.textContent = "Loading new questions…";
        status.textContent = "Loading new questions with the same settings…";
        const stillHere = () => generation === roomSessionGeneration && code === roomCode;
        try {
          await roomRequest("/" + code + "/replay", "POST", {host_token: roomHostToken, round: roomRound});
          if (!stillHere()) return;
          status.textContent = "";
          roomReplayPending = false; // Release first so the new lobby render resets the control.
          await syncRoom(); // The snapshot (waiting, next round) swaps the screen.
        } catch (error) {
          if (!stillHere()) return;
          // The finished results stay on screen; nothing was changed by a failure.
          status.textContent = "Could not start a new round: " + error.message + " Your results are unchanged.";
          button.textContent = "Try again";
          if (error && error.authoritative === false) syncRoom(); // Maybe it did go through: read the truth.
        } finally {
          roomReplayPending = false;
          if (stillHere()) button.disabled = roomReconnecting;
        }
      });
      document.getElementById("end-room").addEventListener("click", async () => {
        if (!roomCode || !roomHostToken || roomActionBlocked()) return;
        if (!window.confirm("End room " + roomCode + " for everyone? Players will be disconnected and the code stops working.")) return;
        const code = roomCode;
        try {
          await roomRequest("/" + code + "/close", "POST", {host_token: roomHostToken});
          safeRoomRemove(sessionStorage, "superquiz-host-" + code);
          leaveRoomView("Room " + code + " ended. You can create a new room.");
        } catch (error) { roomMessage("Could not end the room: " + error.message, true); }
      });
      document.getElementById("room-leave").addEventListener("click", async () => {
        if (!roomCode || !roomPlayerId || roomActionBlocked()) return;
        const code = roomCode;
        try {
          await roomRequest("/" + code + "/leave", "POST", {});
          safeRoomRemove(localStorage, "superquiz-player-" + code);
          leaveRoomView("You left room " + code + ". You can join again with the same link.");
        } catch (error) { roomMessage("Could not leave the room: " + error.message, true); }
      });
      document.getElementById("room-ready-toggle").addEventListener("click", async () => {
        if (!roomCode || !roomPlayerId || roomReadyPending || roomActionBlocked()) return;
        roomReadyPending = true;
        document.getElementById("room-ready-toggle").disabled = true;
        const generation = roomSessionGeneration;
        try {
          await roomRequest("/" + roomCode + "/ready", "POST", {player_id: roomPlayerId, ready: !roomReadyStatus});
          await syncRoom();
        } catch (error) {
          if (generation === roomSessionGeneration) {
            roomMessage("Could not change ready status: " + error.message, true);
            if (error && error.authoritative === false) syncRoom(); // Never resend; read the truth.
          }
        }
        finally { roomReadyPending = false; document.getElementById("room-ready-toggle").disabled = false; }
      });
      document.getElementById("join-room").addEventListener("click", joinNow);
      document.getElementById("room-player-name").addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); joinNow(); }
      });
      codeField.addEventListener("keydown", (event) => { if (event.key === "Enter") document.getElementById("room-player-name").focus(); });
      const copyRoomLink = async () => {
        const field = document.getElementById("room-join-url");
        if (!field.value) { roomMessage("No LAN link is available. Check the Wi-Fi address under Invite players.", true); return; }
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(field.value);
            roomMessage("Join link copied. Share it with anyone on the same Wi-Fi.");
            return;
          }
        } catch (_error) { /* Insecure LAN HTTP origins often deny Clipboard API. */ }
        field.focus(); field.select();
        let copied = false;
        try { copied = document.execCommand("copy"); } catch (_error) { /* Manual copy remains available. */ }
        roomMessage(copied ? "Join link copied." : "Join link selected. Press Ctrl+C (or Copy) to share it.", !copied);
      };
      document.getElementById("copy-room-link").addEventListener("click", copyRoomLink);
      document.getElementById("share-room-link").addEventListener("click", async () => {
        const link = document.getElementById("room-join-url").value;
        if (!link) return;
        try { await navigator.share({title: "Join SuperQuiz " + roomCode, text: "Room " + roomCode, url: link}); }
        catch (error) { if (error.name !== "AbortError") roomMessage("Sharing was unavailable. Try Copy link instead.", true); }
      });
      document.getElementById("apply-room-ip").addEventListener("click", () => {
        const entered = document.getElementById("room-manual-ip").value.trim();
        if (entered && !isPrivateIpv4(entered)) {
          roomMessage("Enter a private IPv4 address belonging to this computer, such as 192.168.1.40.", true);
          return;
        }
        roomManualIp = entered;
        safeRoomStore(sessionStorage, "superquiz-manual-ip-" + roomCode, entered);
        syncRoom();
      });
      document.getElementById("start-room").addEventListener("click", () => runRoomAction("/" + roomCode + "/start", {host_token: roomHostToken, round: roomRound}));
      document.getElementById("reveal-room-answer").addEventListener("click", () => runRoomAction("/" + roomCode + "/reveal", {host_token: roomHostToken, round: roomRound}));
      document.getElementById("next-room-question").addEventListener("click", () => runRoomAction("/" + roomCode + "/next", {host_token: roomHostToken, round: roomRound}));
      // Leaves the room view for the lobby. `keepRoomParam` keeps ?room= for a rejoin.
      const leaveRoomView = (message, keepRoomParam = false) => {
        stopRoomPolling();
        if (roomRevealTimer) { clearInterval(roomRevealTimer); roomRevealTimer = null; }
        roomSessionGeneration += 1;
        roomCode = ""; roomHostToken = ""; roomPlayerId = "";
        renderedRoomQuestion = "";
        roomRound = 1; roomReplayPending = false;
        roomFailures = 0;
        setRoomReconnecting(false);
        resetRoomReview();
        document.getElementById("room-replay-section").hidden = true;
        roomTerminalEl.hidden = true;
        document.body.classList.remove("in-room");
        document.getElementById("wifi-heading").textContent = "Play together over Wi-Fi";
        roomGame.classList.remove("visible");
        roomLobby.style.display = "";
        roomMessage("");
        if (!keepRoomParam) {
          const url = new URL(window.location.href);
          url.searchParams.delete("room");
          window.history.replaceState({}, "", url);
        }
        lobbyMessage(message);
      };
      document.getElementById("back-to-room-setup").addEventListener("click", () => {
        leaveRoomView("You can create a new room or join another. The previous game is unchanged.");
        document.getElementById("room-code").focus();
      });
      document.getElementById("room-terminal-back").addEventListener("click", () => {
        leaveRoomView("");
        els.start.focus();
      });
      document.getElementById("room-terminal-rejoin").addEventListener("click", () => {
        const code = roomTerminalEl.dataset.code || "";
        leaveRoomView("", true);
        codeField.value = code;
        setInviteMode(code);
        document.getElementById("room-player-name").focus();
      });
      document.getElementById("invite-back").addEventListener("click", () => {
        roomSessionGeneration += 1;
        roomCode = ""; roomHostToken = ""; roomPlayerId = "";
        codeField.value = "";
        setInviteMode("");
        lobbyMessage("");
        const url = new URL(window.location.href);
        url.searchParams.delete("room"); // Only the invitation; unrelated parameters stay.
        window.history.replaceState({}, "", url);
        window.scrollTo(0, 0);
        els.start.focus();
      });
      document.getElementById("room-check-lan").addEventListener("click", loadRoomNetwork);
      loadRoomNetwork();
      const roomFromUrl = new URL(window.location.href).searchParams.get("room");
      if (roomFromUrl) {
        const candidate = roomFromUrl.trim().toUpperCase();
        if (/^[A-HJ-NP-Z2-9]{6}$$/.test(candidate)) {
          roomCode = candidate;
          roomHostToken = safeRoomRead(sessionStorage, "superquiz-host-" + roomCode);
          roomPlayerId = safeRoomRead(localStorage, "superquiz-player-" + roomCode);
          roomManualIp = safeRoomRead(sessionStorage, "superquiz-manual-ip-" + roomCode);
          if (!isPrivateIpv4(roomManualIp)) roomManualIp = "";
          document.getElementById("room-manual-ip").value = roomManualIp;
          codeField.value = roomCode;
          if (roomHostToken || roomPlayerId) {
            showRoom(); beginRoomPolling();
            if (roomHostToken) loadRoomNetwork().then(syncRoom);
          } else {
            // First-time guest: dedicated invitation screen, no host/setup controls.
            setInviteMode(roomCode);
            lobbyMessage("");
            // A phone keyboard would cover the invitation; only desktop gets auto-focus.
            const coarse = Boolean(window.matchMedia && window.matchMedia("(pointer: coarse)").matches);
            if (coarse) document.getElementById("invite-heading").focus({preventScroll: true});
            else document.getElementById("room-player-name").focus();
          }
        } else { lobbyMessage("The join link contains an invalid room code. Ask the host for a fresh link.", true); }
      }
      renderIdleState();
    })();
  </script>
</body>
</html>
"""
