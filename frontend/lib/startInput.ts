/** A name for a project from the start of its prompt: "Build me a todo app with..." becomes "Todo app with". */
export function nameFromPrompt(prompt: string): string {
  const text = prompt.trim().split('\n')[0]
    .replace(/^(please\s+)?((can|could) you\s+)?((build|create|make|generate|write|develop)\s+)?(me\s+)?((an?|the)\s+)?/i, '');
  let name = '';
  for (const word of text.split(/\s+/)) {
    if (name && `${name} ${word}`.length > 40) break;
    name = name ? `${name} ${word}` : word.slice(0, 40);
    if (/[.,:;!?]$/.test(word)) break;
  }
  // Don't end on "with", "and", ...
  name = name.replace(/[.,:;!?]+$/, '').replace(/(\s+(with|and|that|which|for|using|in|to|of|an?|the|where|or))+$/i, '');
  return name ? name[0].toUpperCase() + name.slice(1) : 'New project';
}

/** The repository a GitHub link points to, if `text` is just that link: "https://github.com/owner/name/tree/main", or
 *  "github.com/owner/name.git". With `short`, "owner/name" is enough. */
export function parseGitHubLink(text: string, short = false): { owner: string; name: string } | null {
  const match = text.trim().match(/^((?:https?:\/\/)?(?:www\.)?github\.com\/)?([a-z\d-]+)\/([\w.-]+?)(?:\.git)?(?:[/?#]\S*)?$/i);
  if (!match || (!match[1] && !short) || /^\.{1,2}$/.test(match[3])) return null;
  return { owner: match[2], name: match[3] };
}
