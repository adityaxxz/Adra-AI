import axios from 'axios';
import { UserError } from './lib/apiError';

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

// Not worth sending: never indexed, and left out of downloads (backend/repo_zip.py SKIP_DIRS)
const SKIP_UPLOAD_DIRS = new Set(['.git', '.venv', 'venv', '__pycache__', 'node_modules', '.next']);
// Same limits as the backend (MAX_UPLOAD_* in backend/main.py), checked first so a huge folder is refused at once
const MAX_UPLOAD_FILES = 1000;
const MAX_UPLOAD_MB = 25;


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

  uploadFolder: async (files: FileList, repositoryName: string) => {
    const formData = new FormData();
    const wanted = Array.from(files).filter(
      file => !(file as any).webkitRelativePath.split('/').some((part: string) => SKIP_UPLOAD_DIRS.has(part))
    );
    const megabytes = wanted.reduce((sum, file) => sum + file.size, 0) / 1024 ** 2;
    if (wanted.length > MAX_UPLOAD_FILES || megabytes > MAX_UPLOAD_MB) {
      throw new UserError(
        `This folder is too large: ${wanted.length.toLocaleString()} files, ${megabytes.toFixed(1)} MB. `
        + `The limit is ${MAX_UPLOAD_FILES.toLocaleString()} files and ${MAX_UPLOAD_MB} MB.`
      );
    }
    wanted.forEach(file => formData.append('files', file));
    
    formData.append('repository_name', repositoryName);
    
    const response = await api.post('/upload-folder', formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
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

  deleteRepository: async (repositoryId: string) => {
    const response = await api.delete(`/repositories/${repositoryId}`);
    return response.data;
  },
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
    // The run's result is saved just after the WebSocket `complete` frame, so an
    // immediate click can briefly 404; retry a couple of times before giving up.
    for (let attempt = 0; ; attempt++) {
      try {
        const response = await api.post(`/repositories/${repositoryId}/edits/${sessionId}/resolve`, data);
        return response.data;
      } catch (e: any) {
        if (e?.response?.status !== 404 || attempt >= 2) throw e;
        await new Promise(r => setTimeout(r, 1000));
      }
    }
  },
};

export default api;
