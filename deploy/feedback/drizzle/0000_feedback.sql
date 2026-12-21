CREATE TABLE feedback (
  id TEXT PRIMARY KEY NOT NULL,
  submission_id TEXT UNIQUE NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('bug', 'suggestion')),
  message TEXT NOT NULL,
  contact TEXT NOT NULL DEFAULT '',
  version TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'read', 'archived'))
);
--> statement-breakpoint
CREATE INDEX feedback_order ON feedback (created_at DESC, id DESC);
--> statement-breakpoint
CREATE TABLE settings (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
--> statement-breakpoint
CREATE TABLE challenges (
  token TEXT PRIMARY KEY NOT NULL,
  address_key TEXT NOT NULL,
  expires_at INTEGER NOT NULL,
  used INTEGER NOT NULL DEFAULT 0
);
--> statement-breakpoint
CREATE INDEX challenges_expiry ON challenges (expires_at);
--> statement-breakpoint
CREATE TABLE limits (
  bucket TEXT PRIMARY KEY NOT NULL,
  attempts INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);
