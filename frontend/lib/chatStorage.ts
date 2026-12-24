/**
 * chatStorage.ts
 * Repository chats, saved to the user's account so every browser they sign in from shows the same ones.
 *
 * They used to live in localStorage only. Chats still there are uploaded the first time their repository is listed,
 * and a save that fails (offline, server restarting) is kept there and uploaded later the same way.
 */
import { chatsAPI } from '../api-client';
import { userErrorMessage } from './apiError';
import { toast } from './toast';

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  editedFiles?: Record<string, string>;
  originalFiles?: Record<string, string | null>;   // pre-edit content (null = file is new); enables the diff + reject
  editReview?: Record<string, 'pending' | 'accepted' | 'rejected'>;   // missing path = still pending
  timestamp?: string;
  run?: { id: string; mode: 'ask' | 'editor' };   // on a question: the backend session answering it
  runSessionId?: string;       // backend session that produced this reply; what a rating is sent against
  rating?: 'up' | 'down';      // the user's rating of that reply, once saved
  suggestEdit?: string;        // a change asked for in Ask mode; "Run in Edit mode" sends it as an edit
  retry?: { prompt: string; mode: 'ask' | 'editor' };   // a failed run's request, resent by "Try again"
}

export interface ChatSummary {
  id: string;
  title: string;       // auto-generated from first user message
}

export interface RecentChat extends ChatSummary {
  repositoryId: string;
  repositoryName: string;
  updatedAt: string;
}

export interface ChatSession extends ChatSummary {
  messages: ChatMessage[];
}

const LOCAL_KEY = (repoId: string) => `adra_chat_history_${repoId}`;
const ACTIVE_SESSION_KEY = (repoId: string) => `adra_active_session_${repoId}`;
const NEW_CHAT = 'New Chat';

const randomId = () => `${Date.now()}_${Math.random().toString(36).slice(2, 9)}`;

// ---- Building chats ----

/** A brand-new empty chat. It is saved with its first message. */
export function createNewSession(): ChatSession {
  return { id: `session_${randomId()}`, title: NEW_CHAT, messages: [] };
}

export function newMessage(message: Omit<ChatMessage, 'id' | 'timestamp'>, id = `msg_${randomId()}`): ChatMessage {
  return { id, ...message, timestamp: new Date().toISOString() };
}

/** The question still waiting for its reply, if the chat ends with one. */
export function pendingQuestion(chat: ChatSession): ChatMessage | null {
  const last = chat.messages[chat.messages.length - 1];
  return last?.role === 'user' && last.run ? last : null;
}

/** The chat with `changed` added, or replacing the messages with the same id. The same object if nothing differs. */
export function withMessages(chat: ChatSession, changed: ChatMessage[]): ChatSession {
  const byId = new Map(chat.messages.map(m => [m.id, m]));
  if (changed.every(m => JSON.stringify(byId.get(m.id)) === JSON.stringify(m))) return chat;
  changed.forEach(m => byId.set(m.id, m));
  const messages = Array.from(byId.values()).sort((a, b) => (a.timestamp ?? '').localeCompare(b.timestamp ?? ''));
  const firstQuestion = messages.find(m => m.role === 'user')?.content.trim().replace(/\s+/g, ' ');
  const title = chat.title === NEW_CHAT && firstQuestion
    ? (firstQuestion.length > 45 ? firstQuestion.slice(0, 45) + '…' : firstQuestion)
    : chat.title;
  return { ...chat, title, messages };
}

// ---- This browser's copy: chats not uploaded yet ----

// Raw backend progress-start text that older versions of the app mistakenly
// saved as chat messages (e.g. "Indexing repository: <path>...",
// "Processing question: <prompt>...").
const STALE_PROGRESS_MESSAGE = /^(Indexing repository|Processing question):/;

function readLocal(repoId: string): ChatSession[] {
  try {
    const chats: ChatSession[] = JSON.parse(localStorage.getItem(LOCAL_KEY(repoId)) || '[]');
    return chats.map(({ id, title, messages }) => ({
      id, title,
      messages: messages
        .filter(m => !(m.role === 'assistant' && STALE_PROGRESS_MESSAGE.test(m.content)))
        // Older messages have no id; derive it, so uploading the same chat twice can't duplicate them
        .map((m, i) => (m.id ? m : { ...m, id: `${id}_${i}` })),
    })).filter(c => c.messages.length > 0);
  } catch {
    return [];
  }
}

function writeLocal(repoId: string, chats: ChatSession[]): void {
  try {
    if (chats.length) localStorage.setItem(LOCAL_KEY(repoId), JSON.stringify(chats));
    else localStorage.removeItem(LOCAL_KEY(repoId));
  } catch {
    // Storage full or blocked: nothing more we can do here
  }
}

const uploads: Record<string, Promise<void> | undefined> = {};   // the sidebar and the page can both ask at once

function uploadLocal(repoId: string): Promise<void> {
  return (uploads[repoId] ??= (async () => {
    for (const chat of readLocal(repoId)) {
      try {
        await chatsAPI.save(repoId, chat.id, { title: chat.title, messages: chat.messages, origin: TAB_ID });
        writeLocal(repoId, readLocal(repoId).filter(c => c.id !== chat.id));
      } catch {
        // Kept, and tried again next time
      }
    }
  })().finally(() => { uploads[repoId] = undefined; }));
}

// ---- Saved chats ----

let saving: Promise<void> = Promise.resolve();   // saves run in order, and reads wait for them

/** All chats about a repository, most recent first. */
export async function listChats(repoId: string): Promise<ChatSummary[]> {
  await Promise.all([uploadLocal(repoId), saving]);
  const local = readLocal(repoId);   // only what could not be uploaded
  try {
    const saved: ChatSummary[] = await chatsAPI.list(repoId);
    return [...local.filter(c => !saved.some(s => s.id === c.id)), ...saved];
  } catch {
    return local;
  }
}

/** The latest chats across all repositories. */
export async function listRecentChats(): Promise<RecentChat[]> {
  await saving;
  return chatsAPI.recent();
}

/** One chat with its messages, or null if there is none with that id. Throws if the server can't be reached. */
export async function getChat(repoId: string, chatId: string): Promise<ChatSession | null> {
  await Promise.all([uploadLocal(repoId), saving]);
  try {
    return await chatsAPI.get(repoId, chatId);
  } catch (e: any) {
    const local = readLocal(repoId).find(c => c.id === chatId);
    if (local) return local;
    if (e?.response?.status === 404) return null;
    throw e;
  }
}

/** Save the messages just added to or changed in `chat`. */
export function saveMessages(repoId: string, chat: ChatSession, changed: ChatMessage[]): void {
  saving = saving.then(async () => {
    try {
      await chatsAPI.save(repoId, chat.id, { title: chat.title, messages: changed, origin: TAB_ID });
    } catch (e: any) {
      // Refused, not unreachable (their chats are full): say so, or it would only be missing in their other browsers
      if (e?.response?.status === 413) toast(userErrorMessage(e, 'This message could not be saved to your account.'));
      const local = readLocal(repoId);
      const kept = local.find(c => c.id === chat.id) ?? chat;
      writeLocal(repoId, [withMessages(kept, changed), ...local.filter(c => c.id !== chat.id)]);
    }
    announce({ repositoryId: repoId, chatId: chat.id, own: true });
  });
}

export async function renameChat(repoId: string, chatId: string, title: string): Promise<void> {
  await saving;
  await chatsAPI.rename(repoId, chatId, title, TAB_ID);
  announce({ repositoryId: repoId, chatId, own: true, renamed: true });
}

export async function deleteChat(repoId: string, chatId: string): Promise<void> {
  writeLocal(repoId, readLocal(repoId).filter(c => c.id !== chatId));
  await chatsAPI.delete(repoId, chatId, TAB_ID);
  announce({ repositoryId: repoId, chatId, own: true, deleted: true });
}

/** The chat last open in this browser. */
export function getActiveSessionId(repoId: string): string | null {
  return localStorage.getItem(ACTIVE_SESSION_KEY(repoId));
}

export function setActiveSessionId(repoId: string, sessionId: string): void {
  localStorage.setItem(ACTIVE_SESSION_KEY(repoId), sessionId);
}

// ---- Changes, from this tab and from the user's other tabs and browsers ----

export interface ChatChange {
  repositoryId?: string;   // both missing: anything may have changed (the connection was lost for a while)
  chatId?: string;
  own?: boolean;           // made in this tab
  deleted?: boolean;       // these two are only known for changes made in this tab
  renamed?: boolean;
}

const TAB_ID = randomId();
const RECONNECT_MS = 5000;
const listeners = new Set<(change: ChatChange) => void>();
let socket: WebSocket | null = null;

const announce = (change: ChatChange) => listeners.forEach(listener => listener(change));

// The server tells every open browser when a chat changes. One socket per tab, open while anything is listening.
function connect(isReconnect = false): void {
  const token = localStorage.getItem('token');
  if (!token || socket || !listeners.size) return;
  const ws = new WebSocket(`${(process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000').replace('http', 'ws')}/ws/chats`);
  socket = ws;
  ws.onopen = () => ws.send(JSON.stringify({ type: 'auth', token }));
  ws.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.type === 'connected' && isReconnect) announce({});
    if (message.type === 'chat_changed' && message.origin !== TAB_ID) {
      announce({ repositoryId: message.repository_id, chatId: message.chat_id });
    }
  };
  ws.onclose = (event) => {
    if (socket !== ws) return;
    socket = null;
    if (event.code !== 1008) setTimeout(() => connect(true), RECONNECT_MS);   // 1008: the login is no longer valid
  };
}

const onVisible = () => { if (document.visibilityState === 'visible') announce({}); };   // e.g. after the laptop slept

/** Call `listener` whenever a chat changes, in this tab or anywhere else the user is signed in. Returns an unsubscribe. */
export function onChatsChanged(listener: (change: ChatChange) => void): () => void {
  if (!listeners.size) document.addEventListener('visibilitychange', onVisible);
  listeners.add(listener);
  connect();
  return () => {
    listeners.delete(listener);
    if (listeners.size) return;
    document.removeEventListener('visibilitychange', onVisible);
    const ws = socket;
    socket = null;
    ws?.close();
  };
}
