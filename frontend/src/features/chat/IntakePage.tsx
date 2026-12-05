import { useMutation } from "@tanstack/react-query";
import { useRef, useState, type FormEvent } from "react";

import { ApiError, apiRequest } from "../../api/client";
import type { ChatReply } from "../../api/types";

interface Line {
  from: "bot" | "you";
  text: string;
}

/** Public lead intake. Scripted questions; no AI involved. */
export default function IntakePage() {
  const [lines, setLines] = useState<Line[]>([]);
  const [input, setInput] = useState("");
  const session = useRef<{ id: string; token: string } | null>(null);
  const [status, setStatus] = useState<string>("idle");

  const start = useMutation({
    mutationFn: () => apiRequest<ChatReply>("/chat/sessions", { method: "POST", noRefresh: true }),
    onSuccess: (r) => {
      session.current = { id: r.session_id, token: r.session_token ?? "" };
      setStatus(r.status);
      setLines([{ from: "bot", text: r.question ?? "" }]);
    },
  });
  const send = useMutation({
    mutationFn: (message: string) =>
      apiRequest<ChatReply>(`/chat/sessions/${session.current?.id}/messages`, {
        method: "POST",
        json: { message },
        headers: { "X-Chat-Token": session.current?.token ?? "" },
        noRefresh: true,
      }),
    onSuccess: (r) => {
      setStatus(r.status);
      setLines((l) => [
        ...l,
        ...(r.error ? [{ from: "bot" as const, text: r.error }] : []),
        { from: "bot" as const, text: r.question ?? "" },
      ]);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const message = input.trim();
    if (!message || send.isPending) return;
    setLines((l) => [...l, { from: "you", text: message }]);
    setInput("");
    send.mutate(message);
  };
  const error = (start.error ?? send.error) as ApiError | null;
  const open = status === "open";

  return (
    <div className="auth-page">
      <div className="card chat">
        <h1>
          Talk to <span className="brand-a">A</span>Insurtech
        </h1>
        <p className="muted small">
          Please do not share confidential or personal policy data in this chat.
        </p>
        <div className="chat-log" aria-live="polite">
          {lines.map((l, i) => (
            <p key={i} className={`bubble ${l.from}`}>
              {l.text}
            </p>
          ))}
        </div>
        {error && (
          <p role="alert" className="field-error">
            {error.status === 429 ? "Too many messages. Please try later." : error.message}
          </p>
        )}
        {status === "idle" ? (
          <button
            type="button"
            className="primary"
            onClick={() => start.mutate()}
            disabled={start.isPending}
          >
            Start
          </button>
        ) : open ? (
          <form onSubmit={submit} className="chat-input">
            <label className="sr-only" htmlFor="chat-msg">
              Your answer
            </label>
            <input
              id="chat-msg"
              value={input}
              maxLength={2000}
              autoFocus
              onChange={(e) => setInput(e.target.value)}
            />
            <button type="submit" className="primary" disabled={send.isPending}>
              Send
            </button>
          </form>
        ) : null}
      </div>
    </div>
  );
}
