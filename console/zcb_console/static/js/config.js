


export const DEFAULT_LIMITS = { max_upload_bytes: 50 * 1024 * 1024, max_message_chars: 20000 };


export const STREAM_WATCHDOG_MS = 50000;
export const STREAM_RETRY_MAX_MS = 30000;


export const PAGE_SIZE = 50;


export const COMMANDS_STALE_MS = 60000;


export const WIDE_QUERY = '(min-width: 900px)';


export const BACKENDS = {
  claude: { mark: 'Cl', name: 'Claude Code' },
  codex: { mark: 'Cx', name: 'Codex' },
  antigravity: { mark: 'Ag', name: 'Antigravity' },
};
export const BACKEND_ORDER = ['claude', 'codex', 'antigravity'];



export const REACTION_GLYPHS = {
  hourglass: '⏳',
  eyes: '👀',
  check: '✅',
  cross_mark: '❌',
  stop_button: '⏹️',
  book: '📖',
};
