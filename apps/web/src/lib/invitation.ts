// What a terminal, a mail program or a chat adds when a long code is copied: spaces, line breaks,
// zero-width characters, quotes and angle brackets. None of them is ever part of a code.
const NOISE = /[\s\u200b-\u200d\u2060"'<>]/g;

// The shape the service gives a code: a kind, two IDs, and 32 random bytes in URL-safe base64,
// which is always 43 characters. Its exact length is what tells the code from words copied after it.
const CODE = /inv1\.[a-z0-9_]+\.[a-z0-9_]+\.[A-Za-z0-9_-]{43}/;

/** The invitation code in what a person pasted: the code itself, or the whole link that carries it. */
export function invitationCode(pasted: string): string {
  const text = decoded(pasted).replace(NOISE, "");
  const code = CODE.exec(text)?.[0];
  if (code) return code;
  // Not the known shape, for example because a part is missing. The service has the last word on it.
  const inLink = /[?&]token=([^&#]*)/.exec(text)?.[1];
  if (inLink !== undefined) return inLink;
  // A link without a code carries nothing to use.
  return text.includes("://") ? "" : text;
}

function decoded(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}
