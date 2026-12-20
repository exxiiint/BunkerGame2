(() => {
  const body = document.body;
  let isSubmitting = false;
  const pollUrl = body.dataset.pollUrl;
  const stateKey = body.dataset.stateKey;
  const gameWsUrl = body.dataset.gameWsUrl;
  const lobbyWsUrl = body.dataset.lobbyWsUrl;

  document.addEventListener("submit", () => {
    isSubmitting = true;
  });

  const wsUrl = (path) => {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}${path}`;
  };

  const reloadNow = () => {
    if (!isSubmitting) {
      window.location.reload();
    }
  };

  if (gameWsUrl) {
    try {
      const socket = new WebSocket(wsUrl(gameWsUrl));
      socket.addEventListener("message", reloadNow);
    } catch {
      // Polling below remains as a fallback.
    }
  }

  if (lobbyWsUrl) {
    try {
      const socket = new WebSocket(wsUrl(lobbyWsUrl));
      socket.addEventListener("message", reloadNow);
    } catch {
      // Lobby polling below remains as a fallback.
    }
  }

  if (pollUrl && stateKey) {
    window.setInterval(async () => {
      if (document.hidden || isSubmitting) {
        return;
      }
      try {
        const response = await fetch(pollUrl, {
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
        if (!response.ok) {
          return;
        }
        const state = await response.json();
        const nextKey = [
          state.game_id,
          state.round_no,
          state.phase,
          state.status,
          state.latest_event_id,
        ].join(":");
        if (nextKey !== stateKey) {
          window.location.reload();
        }
      } catch {
        // Network hiccups should not interrupt the table.
      }
    }, gameWsUrl ? 5000 : 1000);
  }

  if (body.dataset.lobbyRefresh === "true") {
    window.setInterval(() => {
      if (!document.hidden && !isSubmitting && document.activeElement?.tagName !== "INPUT") {
        window.location.reload();
      }
    }, lobbyWsUrl ? 8000 : 2000);
  }

  const statusModal = document.querySelector("[data-status-modal]");
  if (statusModal) {
    const modalKey = statusModal.dataset.statusModalKey;
    const storageKey = modalKey ? `bunker.closedStatusModal.${modalKey}` : "";
    if (storageKey && localStorage.getItem(storageKey) === "1") {
      statusModal.hidden = true;
    }

    statusModal.querySelector("[data-status-modal-close]")?.addEventListener("click", () => {
      if (storageKey) {
        localStorage.setItem(storageKey, "1");
      }
      statusModal.hidden = true;
    });
  }
})();
