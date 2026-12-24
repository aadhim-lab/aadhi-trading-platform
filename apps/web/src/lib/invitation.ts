// What a terminal, a mail program or a chat adds when a long code is copied: spaces, line breaks,
// zero-width characters, quotes and angle brackets. None of them is ever part of a code.
const NOISE = /[\s\u200b-\u200d\u2060"'<>]/g;

/** The invitation code in what a person pasted: the code itself, or the whole link that carries it. */
export function invitationCode(pasted: string): string {
  const text = pasted.replace(NOISE, "");
  const inLink = /[?&]token=([^&#]*)/.exec(text)?.[1];
  if (inLink !== undefined) return decoded(inLink).replace(NOISE, "");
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
