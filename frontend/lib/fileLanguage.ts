// File extension -> Monaco language, for the diff and the file viewer
const LANGUAGES: Record<string, string> = {
  py: 'python', ts: 'typescript', tsx: 'typescript', js: 'javascript', jsx: 'javascript', mjs: 'javascript', cjs: 'javascript',
  json: 'json', md: 'markdown', html: 'html', vue: 'html', svelte: 'html', css: 'css', scss: 'scss', yml: 'yaml', yaml: 'yaml',
  java: 'java', kt: 'kotlin', scala: 'scala', swift: 'swift', cs: 'csharp', go: 'go', rs: 'rust', rb: 'ruby', php: 'php', lua: 'lua',
  dart: 'dart', sh: 'shell', sql: 'sql', c: 'c', h: 'cpp', cpp: 'cpp', cc: 'cpp', cxx: 'cpp', hpp: 'cpp', proto: 'proto', toml: 'ini',
};

export function languageOf(path: string): string {
  const name = path.split('/').pop()!.toLowerCase();
  return name === 'dockerfile' ? 'dockerfile' : LANGUAGES[name.split('.').pop() ?? ''] ?? 'plaintext';
}
