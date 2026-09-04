import { StrictMode, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";

const STORAGE_KEY = "dar-listings-chat-v1";
const newConversation = () => ({ id: crypto.randomUUID(), title: "New conversation", messages: [], updatedAt: Date.now() });
const safeLoad = () => { try { const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)); return Array.isArray(saved) && saved.length ? saved : [newConversation()]; } catch { return [newConversation()]; } };
const apiErrorMessage = (data, fallback) => {
  if (typeof data?.detail === "string") return data.detail;
  if (Array.isArray(data?.detail)) return data.detail.map((item) => item?.msg).filter(Boolean).join("; ") || fallback;
  if (typeof data?.message === "string") return data.message;
  return fallback;
};

function App() {
  const initialConversations = useMemo(() => safeLoad(), []);
  const [conversations, setConversations] = useState(initialConversations);
  const [activeId, setActiveId] = useState(initialConversations[0].id);
  const [input, setInput] = useState("");
  const [source, setSource] = useState("all");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const controller = useRef(null);
  const active = conversations.find((item) => item.id === activeId) || conversations[0];

  useEffect(() => localStorage.setItem(STORAGE_KEY, JSON.stringify(conversations)), [conversations]);
  useEffect(() => {
    const closeOnEscape = (event) => { if (event.key === "Escape") setSidebarOpen(false); };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, []);
  const updateActive = (updater) => setConversations((items) => items.map((item) => item.id === active.id ? updater(item) : item));
  const createChat = () => { const next = newConversation(); setConversations((items) => [next, ...items]); setActiveId(next.id); setInput(""); setSidebarOpen(false); };
  const choosePrompt = (prompt) => { setInput(prompt); document.querySelector("textarea")?.focus(); };

  const appendToken = (assistantId, text) => updateActive((chat) => ({ ...chat, messages: chat.messages.map((message) => message.id === assistantId ? { ...message, content: message.content + text } : message) }));
  const updateAssistant = (assistantId, patch) => updateActive((chat) => ({ ...chat, messages: chat.messages.map((message) => message.id === assistantId ? { ...message, ...patch } : message), updatedAt: Date.now() }));

  async function submit(event) {
    event?.preventDefault();
    const question = input.trim();
    if (!question || busy) return;
    const user = { id: crypto.randomUUID(), role: "user", content: question };
    const assistant = { id: crypto.randomUUID(), role: "assistant", content: "", citations: [], pending: true };
    const history = active.messages.slice(-12).map(({ role, content }) => ({ role, content: content.slice(0, 1500) })).filter((item) => item.content);
    updateActive((chat) => ({ ...chat, title: chat.messages.length ? chat.title : question.slice(0, 36), messages: [...chat.messages, user, assistant], updatedAt: Date.now() }));
    setInput(""); setBusy(true); setStatus("Searching verified listings…");
    controller.current = new AbortController();
    try {
      const response = await fetch("/api/chat/stream", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: question, source, history }), signal: controller.current.signal });
      if (!response.ok || !response.body) { const data = await response.json().catch(() => ({})); throw new Error(apiErrorMessage(data, "Unable to start the response")); }
      const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = "";
      while (true) {
        const { done, value } = await reader.read(); if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split("\n\n"); buffer = events.pop() || "";
        for (const chunk of events) {
          const eventName = chunk.match(/^event: (.+)$/m)?.[1]; const raw = chunk.match(/^data: (.+)$/m)?.[1];
          if (!eventName || !raw) continue;
          const data = JSON.parse(raw);
          if (eventName === "meta") { updateAssistant(assistant.id, { citations: data.citations || [] }); setStatus("Writing a source-grounded answer…"); }
          if (eventName === "token") appendToken(assistant.id, data.text || "");
          if (eventName === "error") updateAssistant(assistant.id, { content: apiErrorMessage(data, "The AI service is temporarily unavailable.") });
        }
      }
      updateAssistant(assistant.id, { pending: false });
    } catch (error) {
      if (error.name !== "AbortError") updateAssistant(assistant.id, { content: `Sorry, ${error.message}.`, pending: false });
    } finally { setBusy(false); setStatus(""); controller.current = null; }
  }

  const empty = !active.messages.length;
  return <div className="app-shell">
    <button className={sidebarOpen ? "sidebar-backdrop open" : "sidebar-backdrop"} onClick={() => setSidebarOpen(false)} aria-label="Close conversation menu" tabIndex={sidebarOpen ? 0 : -1} />
    <aside id="conversation-sidebar" className={sidebarOpen ? "sidebar open" : "sidebar"} aria-label="Conversations"><div className="brand"><span className="brand-mark">D</span><span>Dar Assistant</span><button className="close-sidebar" onClick={() => setSidebarOpen(false)} aria-label="Close conversation menu">×</button></div><button className="new-chat" onClick={createChat}>＋ New chat</button><div className="history-label">Recent</div><nav className="history">{conversations.map((chat) => <button key={chat.id} onClick={() => { setActiveId(chat.id); setSidebarOpen(false); }} className={chat.id === active.id ? "history-item active" : "history-item"}>{chat.title}</button>)}</nav><div className="sidebar-foot">Public listing data only<br/>Verify availability with sources.</div></aside>
    <main className="chat-pane"><header><button className="menu-button" onClick={() => setSidebarOpen(true)} aria-label="Open conversation menu" aria-controls="conversation-sidebar" aria-expanded={sidebarOpen}>☰</button><div className="header-title"><h1>DarGlobal & Wasalt</h1><p>Property research, grounded in public listings.</p></div><select value={source} onChange={(event) => setSource(event.target.value)} aria-label="Listing source"><option value="all">All sources</option><option value="dar_global">DarGlobal</option><option value="wasalt">Wasalt</option></select></header>
      <section className={empty ? "messages empty" : "messages"}>{empty ? <div className="welcome"><div className="welcome-icon">✦</div><h2>How can I help with your property search?</h2><p>Ask about property types or features found in the collected catalogue.</p><div className="prompts"><button onClick={() => choosePrompt("Show apartments")}>Show apartments</button><button onClick={() => choosePrompt("Show villas")}>Show villas</button><button onClick={() => choosePrompt("Show land listings")}>Show land listings</button></div></div> : active.messages.map((message) => <article key={message.id} className={`message ${message.role}`}><div className="avatar">{message.role === "user" ? "You" : "D"}</div><div className="bubble">{message.pending && !message.content ? <div className="thinking"><i></i><i></i><i></i><span>{status || "Thinking…"}</span></div> : <div className="answer-text">{message.content}</div>}{!message.pending && message.citations?.length > 0 && <div className="citations"><small>Sources</small>{message.citations.map((citation) => <a key={citation.url} href={citation.url} target="_blank" rel="noreferrer">↗ {citation.title}<span>{citation.source.replace("_", " ")}</span></a>)}</div>}</div></article>)}</section>
      <footer><form onSubmit={submit} className="composer"><textarea value={input} onChange={(event) => setInput(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); submit(); } }} placeholder="Message Dar Assistant…" maxLength="1500" rows="1" disabled={busy} /><button type="submit" disabled={!input.trim() || busy} aria-label="Send message">↑</button></form><p>Responses use retrieved public listing data. Do not share personal or payment information.</p></footer>
    </main>
  </div>;
}

createRoot(document.getElementById("root")).render(<StrictMode><App /></StrictMode>);
