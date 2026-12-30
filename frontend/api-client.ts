import axios from 'axios';
import { UserError } from './lib/apiError';
import type { FolderFile } from './lib/folder';

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

const api = axios.create({
  baseURL: API_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Add token to requests if available
api.interceptors.request.use((config) => {
  if (typeof window !== 'undefined') {
    const token = localStorage.getItem('token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
  }
  return config;
});

// The login token expires after 24 hours. The pages only check that a token exists and show the saved user, so an
// expired token used to look signed in while every request failed, leaving an empty dashboard until the user signed
// out and in again. When the backend rejects the token we sent, drop the stale login and go to the sign-in page.
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const sentToken = !!error?.config?.headers?.Authorization;
    if (error?.response?.status === 401 && sentToken && typeof window !== 'undefined') {
      localStorage.removeItem('token');
      localStorage.removeItem('user');
      window.location.href = '/';
    }
    return Promise.reject(error);
  },
);

// The sign-in this tab started. Google and GitHub send `state` back with the user; without the check, a link could
// finish an attacker's sign-in here, and the user would work (and upload code) inside the attacker's account.
const OAUTH_STATE_KEY = 'adra_oauth_state';

// Auth API
export const authAPI = {
  getAuthUrl: async (provider: 'google' | 'github') => {
    const redirectUri = `${window.location.origin}/auth/${provider}/callback`;
    const response = await api.get(`/auth/${provider}/login`, {
      params: { redirect_uri: redirectUri }
    });
    const state = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
    sessionStorage.setItem(OAUTH_STATE_KEY, state);
    const url = new URL(response.data.authorization_url);
    url.searchParams.set('state', state);
    return url.toString();
  },

  handleCallback: async (provider: 'google' | 'github', code: string, state: string | null) => {
    const expected = sessionStorage.getItem(OAUTH_STATE_KEY);
    sessionStorage.removeItem(OAUTH_STATE_KEY);
    if (!expected || state !== expected) {
      throw new UserError("This sign-in wasn't started here, or it took too long. Please try again.");
    }
    const redirectUri = `${window.location.origin}/auth/${provider}/callback`;
    const response = await api.get(`/auth/${provider}/callback`, {
      params: { code, redirect_uri: redirectUri }
    });
    return response.data;
  },

  getCurrentUser: async () => {
    const response = await api.get('/auth/me');
    return response.data;
  },
};

// Projects API
export const projectsAPI = {
  createProject: async (data: { name: string; description?: string; prompt: string }) => {
    const response = await api.post('/projects', data);
    return response.data;
  },

  listProjects: async () => {
    const response = await api.get('/projects');
    return response.data;
  },

  getProject: async (projectId: string) => {
    const response = await api.get(`/projects/${projectId}`);
    return response.data;
  },

  renameProject: async (projectId: string, name: string) => {
    await api.patch(`/projects/${projectId}`, { name });
  },

  deleteProject: async (projectId: string) => {
    const response = await api.delete(`/projects/${projectId}`);
    return response.data;
  },

  /** Copies a completed project into a new repository (or returns the one already made). */
  openAsRepository: async (projectId: string): Promise<{ repository_id: string; created: boolean }> => {
    const response = await api.post(`/projects/${projectId}/repository`);
    return response.data;
  },

  downloadProject: async (projectId: string) => {
    const response = await api.get(`/projects/${projectId}/download`, {
      responseType: 'blob'
    });
    return response.data;
  },
};

// Repositories API
export const repositoriesAPI = {
  createRepository: async (data: {
    name: string;
    url?: string;
    local_path?: string;
    provider: string;
  }) => {
    const response = await api.post('/repositories', data);
    return response.data;
  },

  uploadFolder: async (files: FolderFile[], repositoryName: string, onProgress: (percent: number) => void) => {
    const formData = new FormData();
    files.forEach(({ path, file }) => formData.append('files', file, path));
    formData.append('repository_name', repositoryName);

    const response = await api.post('/upload-folder', formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
      onUploadProgress: ({ loaded, total }) => { if (total) onProgress(Math.round((loaded / total) * 100)); },
    });
    return response.data;
  },

  listRepositories: async () => {
    const response = await api.get('/repositories');
    return response.data;
  },

  getRepository: async (repositoryId: string) => {
    const response = await api.get(`/repositories/${repositoryId}`);
    return response.data;
  },

  indexRepository: async (repositoryId: string, sessionId: string) => {
    const response = await api.post(`/repositories/${repositoryId}/index`, null, {
      params: { session_id: sessionId }
    });
    return response.data;
  },

  downloadRepository: async (repositoryId: string): Promise<Blob> => {
    const response = await api.get(`/repositories/${repositoryId}/download`, {
      responseType: 'blob'
    });
    return response.data;
  },

  renameRepository: async (repositoryId: string, name: string) => {
    await api.patch(`/repositories/${repositoryId}`, { name });
  },

  deleteRepository: async (repositoryId: string) => {
    const response = await api.delete(`/repositories/${repositoryId}`);
    return response.data;
  },
};

export interface MyLimits {
  requests: {
    limit: number | null;           // per day; null: no limit
    left: number | null;
    next_at: string | null;         // when the next used request comes back; null: none used
    blocked_until: string | null;   // set while a request would be refused
  };
  can_create_project: boolean;
  can_add_github: boolean;
  can_upload_folder: boolean;
  can_open_admin: boolean;
}

export const accountAPI = {
  getLimits: async (): Promise<MyLimits> => (await api.get('/me/limits')).data,
};

/** Where a code editor connects (backend/mcp_server.py). */
export const MCP_URL = `${API_URL.replace(/\/$/, '')}/mcp`;

export interface AccessKey {
  id: string;
  name: string;
  hint: string;                  // the last characters of the key
  created_at: string;
  expires_at: string;
  last_used_at: string | null;
  expired: boolean;
}

export const accessKeysAPI = {
  list: async (): Promise<AccessKey[]> => (await api.get('/access-keys')).data,
  /** The reply is the only place `key` is ever shown. */
  create: async (name: string): Promise<AccessKey & { key: string }> => (await api.post('/access-keys', { name })).data,
  remove: async (id: string) => { await api.delete(`/access-keys/${id}`); },
};

// Generation API
export const generationAPI = {
  startGeneration: async (data: {
    prompt: string;
    mode: 'generation' | 'editing' | 'question_answering';
    project_id?: string;
    repository_id?: string;
    recursion_limit?: number;
    session_id?: string;
    chat_id?: string;   // the chat a question belongs to, so it can refer to what was said before
  }) => {
    const response = await api.post('/generate', data);
    return response.data;
  },

  getSession: async (sessionId: string) => {
    const response = await api.get(`/sessions/${sessionId}`);
    return response.data;
  },

  listSessions: async (limit: number = 20) => {
    const response = await api.get('/sessions', { params: { limit } });
    return response.data;
  },
};

// Chats about a repository, saved to the user's account (lib/chatStorage.ts is what the app uses)
export const chatsAPI = {
  recent: async () => (await api.get('/chats/recent')).data,
  list: async (repositoryId: string) => (await api.get(`/repositories/${repositoryId}/chats`)).data,
  get: async (repositoryId: string, chatId: string) => (await api.get(`/repositories/${repositoryId}/chats/${chatId}`)).data,
  save: async (repositoryId: string, chatId: string, data: { title: string; messages: object[]; origin: string }) =>
    (await api.put(`/repositories/${repositoryId}/chats/${chatId}`, data)).data,
  rename: async (repositoryId: string, chatId: string, title: string, origin: string) =>
    (await api.patch(`/repositories/${repositoryId}/chats/${chatId}`, { title, origin })).data,
  delete: async (repositoryId: string, chatId: string, origin: string) =>
    (await api.delete(`/repositories/${repositoryId}/chats/${chatId}`, { params: { origin } })).data,
};

export const feedbackAPI = {
  // Rate the run behind a chat message (one run per backend session). Rating again replaces it.
  submit: async (data: { session_id: string; rating: 'up' | 'down'; comment?: string }) => {
    const response = await api.post('/feedback', data);
    return response.data;
  },
};

export interface AdminEvalSummary {
  mode: string;
  graded: number;
  judged: number;
  avg_score: number | null;
  pass_rate: number | null;
}

export interface AdminEvalItem {
  run_id: string;
  graded_at: string | null;
  mode: string;
  trigger: 'sample' | 'thumbs_down';
  score: number | null;
  passed: boolean | null;
  rationale: string | null;
  evaluator: string;
  user_rating: 'up' | 'down' | null;
  prompt: string;
}

interface RefillingQuota {
  limit: number;
  used: number;
  remaining: number;
  full_at: string | null;       // null: nothing used
  reported_at: string | null;   // when Groq last reported it; null: counted by this app
}

export interface AdminQuota {
  embeddings: { model: string; limit: number; used: number; remaining: number; exhausted: boolean; resets_at: string };
  groq: { model: string; requests: RefillingQuota; tokens: RefillingQuota } | null;   // null: another LLM provider is set
  backup: { model: string; limit: number; used: number; remaining: number; resets_at: string } | null;   // null: turned off
}

// Admin-only (users.role = ADMIN)
export const adminAPI = {
  getQuota: async (): Promise<AdminQuota> => (await api.get('/admin/quota')).data,

  // The judge's verdicts on real runs (online evals)
  listEvals: async (limit = 50): Promise<{ summary: AdminEvalSummary[]; items: AdminEvalItem[] }> => {
    const response = await api.get('/admin/evals', { params: { limit } });
    return response.data;
  },
};

export const editsAPI = {
  // Accept/reject the files one editing run changed. `edited` holds hand-edited content for accepted files.
  resolve: async (
    repositoryId: string,
    sessionId: string,
    data: { accept: string[]; reject: string[]; edited: Record<string, string> }
  ): Promise<{ review: Record<string, 'pending' | 'accepted' | 'rejected'>; conflicts: string[] }> => {
    // The run's result is saved just after the WebSocket `complete` frame, so an immediate click can briefly get a
    // 404 or "another edit is running" (409); retry a couple of times before giving up.
    for (let attempt = 0; ; attempt++) {
      try {
        const response = await api.post(`/repositories/${repositoryId}/edits/${sessionId}/resolve`, data);
        return response.data;
      } catch (e: any) {
        if (![404, 409].includes(e?.response?.status) || attempt >= 2) throw e;
        await new Promise(r => setTimeout(r, 1000));
      }
    }
  },
};

export default api;
