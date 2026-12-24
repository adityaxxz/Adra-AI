import type { Monaco } from '@monaco-editor/react';
import type { Theme } from './theme';

export const editorTheme = (theme: Theme) => (theme === 'light' ? 'adra-light' : 'vs-dark');

/** For Monaco's `beforeMount`: its light theme on the site's soft grey (--bg-surface) instead of white. */
export function defineEditorThemes(monaco: Monaco) {
  monaco.editor.defineTheme('adra-light', {
    base: 'vs', inherit: true, rules: [],
    colors: { 'editor.background': '#f7f7fa', 'editorGutter.background': '#f7f7fa' },
  });
}
