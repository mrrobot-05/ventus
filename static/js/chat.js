/* Customer chat: JSON posting plus an SSE timeline of agent activity. */
(function () {
  "use strict";

  var app = document.getElementById("chat-app");
  if (!app) {
    return;
  }

  var messagesUrl = app.getAttribute("data-messages-url");
  var eventsUrl = app.getAttribute("data-events-url");
  var hasRuns = app.getAttribute("data-has-runs") === "1";
  var form = document.getElementById("chat-form");
  var input = document.getElementById("chat-text");
  var submit = document.getElementById("chat-submit");
  var messageList = document.getElementById("chat-messages");
  var timeline = document.getElementById("chat-timeline");
  var errorBox = document.getElementById("chat-error");
  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = meta ? meta.getAttribute("content") : "";
  var source = null;
  var lastId = 0;
  var resumeTimer = null;
  var resumeCount = 0;
  var MAX_RESUMES = 5;

  function showError(message) {
    errorBox.textContent = message || "Something went wrong. Please try again.";
    errorBox.hidden = false;
  }

  function clearError() {
    errorBox.textContent = "";
    errorBox.hidden = true;
  }

  function busy(isBusy) {
    submit.disabled = isBusy;
    input.disabled = isBusy;
  }

  function appendMessage(role, content, messageId) {
    if (messageId && messageList.querySelector('[data-message-id="' + messageId + '"]')) {
      return;
    }
    var empty = messageList.querySelector(".muted");
    if (empty) {
      empty.remove();
    }
    var item = document.createElement("article");
    item.className = "chat__message chat__message--" + (role === "agent" ? "agent" : "customer");
    if (messageId) {
      item.setAttribute("data-message-id", String(messageId));
    }
    var label = document.createElement("strong");
    label.textContent = role === "agent" ? "Maya" : "You";
    var body = document.createElement("p");
    body.textContent = content || "";
    item.appendChild(label);
    item.appendChild(body);
    messageList.appendChild(item);
    messageList.scrollTop = messageList.scrollHeight;
  }

  function describe(type, payload) {
    payload = payload || {};
    switch (type) {
      case "run_started":
        return (payload.kind || "Agent") + " run started" +
          (payload.model ? " · " + payload.model : "");
      case "step": {
        var parts = [];
        if (payload.text) {
          parts.push(payload.text);
        }
        if (payload.tool_calls && payload.tool_calls.length) {
          parts.push("tools: " + payload.tool_calls.map(function (call) {
            return call.name;
          }).join(", "));
        }
        return parts.join(" — ") || "Step " + (payload.step || "");
      }
      case "tool_call":
        return payload.name + " " + JSON.stringify(payload.arguments || {});
      case "tool_result":
        return payload.name + (payload.ok ? "" : " (failed)") + ": " + (payload.content || "");
      case "message":
        return (payload.role || "agent") + ": " + (payload.content || payload.text || "");
      case "run_finished":
        return "Run finished" + (payload.duration_ms ? " in " + payload.duration_ms + " ms" : "");
      case "run_failed":
        return payload.error || "Run failed";
      case "note":
        return payload.text || payload.note || payload.message || "";
      case "decision":
        return payload.decision || payload.note || "";
      default:
        return JSON.stringify(payload);
    }
  }

  function addTimelineItem(id, type, payload) {
    var empty = timeline.querySelector(".muted");
    if (empty) {
      empty.remove();
    }
    var item = document.createElement("li");
    item.className = "chat__event chat__event--" + type;
    item.setAttribute("data-event-id", String(id));

    var badge = document.createElement("span");
    badge.className = "badge badge--" +
      (type === "run_failed" ? "danger" : type === "run_finished" ? "success" : "neutral");
    badge.textContent = type.replace(/_/g, " ");

    var detail = document.createElement("span");
    detail.textContent = describe(type, payload);

    item.appendChild(badge);
    item.appendChild(detail);
    timeline.appendChild(item);
    timeline.scrollTop = timeline.scrollHeight;
  }

  function closeStream() {
    if (resumeTimer) {
      clearTimeout(resumeTimer);
      resumeTimer = null;
    }
    if (source) {
      source.close();
      source = null;
    }
    app.classList.remove("chat--streaming");
  }

  function openStream() {
    if (resumeTimer) {
      clearTimeout(resumeTimer);
      resumeTimer = null;
    }
    closeStream();
    source = new EventSource(eventsUrl + "?after=" + lastId);
    app.classList.add("chat--streaming");

    // The server sends this once all runs (including a follow-up manager run)
    // have settled. Until then, keep listening even after run_finished.
    source.addEventListener("stream_end", function (event) {
      var payload = {};
      try {
        payload = JSON.parse(event.data || "{}");
      } catch (error) {
        payload = {};
      }
      // A slow run can outlive the stream window. Resume from lastId so the
      // timeline keeps following it, but bound the retry loop and keep the
      // composer busy while the run is still active.
      if (payload.reason === "timeout" && payload.running === true) {
        if (resumeCount < MAX_RESUMES) {
          closeStream();
          busy(true);
          resumeCount += 1;
          resumeTimer = setTimeout(function () {
            resumeTimer = null;
            openStream();
          }, 1000);
          return;
        }
        showError(
          "This run is taking longer than expected. Reload the page to keep following it."
        );
      }
      closeStream();
      busy(false);
    });
    // EventSource reconnects automatically on errors; the stream has its own
    // lifecycle, so stop here instead of looping on a closed connection.
    source.onerror = function () {
      // A scheduled resume owns the stream now; let it restore the idle state.
      if (resumeTimer) {
        return;
      }
      closeStream();
      busy(false);
    };

    [
      "run_started", "step", "tool_call", "tool_result", "message",
      "run_finished", "run_failed", "note", "decision"
    ].forEach(function (type) {
      source.addEventListener(type, function (event) {
        var id = parseInt(event.lastEventId, 10);
        if (!isNaN(id) && id > lastId) {
          lastId = id;
        }
        var payload = {};
        try {
          payload = JSON.parse(event.data || "{}");
        } catch (error) {
          payload = {text: event.data};
        }
        // The turn-complete marker is a stream signal, not a timeline entry.
        if (type === "note" && payload.kind === "turn_complete") {
          return;
        }
        addTimelineItem(id || lastId, type, payload);
        if (type === "message" && payload.message_id) {
          appendMessage(payload.role, payload.content || payload.text, payload.message_id);
        }
        if (type === "run_failed") {
          // A nested risk run can fail while the manager handoff continues;
          // only stream_end (or an error) closes the stream.
          showError(payload.error || "The agent run failed.");
        }
        // run_finished is intentionally not terminal: a manager run follows.
      });
    });
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    clearError();
    resumeCount = 0;
    busy(true);

    fetch(messagesUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-CSRFToken": csrfToken
      },
      body: JSON.stringify({message: input.value})
    })
      .then(function (response) {
        return response.json().catch(function () {
          return {};
        }).then(function (data) {
          if (!response.ok || !data.ok) {
            throw new Error(data.error || "Could not send your message.");
          }
          return data;
        });
      })
      .then(function (data) {
        appendMessage(data.role, data.content, data.message_id);
        input.value = "";
        openStream();
      })
      .catch(function (error) {
        showError(error.message);
        busy(false);
      });
  });

  if (hasRuns) {
    openStream();
  }
})();
