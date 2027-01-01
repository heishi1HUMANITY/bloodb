// Zero-dependency RFC 8259 JSON utilities that preserve exact 64-bit integer literals.
// Used by the BlooDB Browser Playground for formatting, command splitting, and display.

function tokenizeJson(text) {
  const tokens = [];
  const len = text.length;
  let i = 0;

  while (i < len) {
    const ch = text[i];
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") {
      i += 1;
      continue;
    }

    if (ch === "{" || ch === "}" || ch === "[" || ch === "]" || ch === ":" || ch === ",") {
      tokens.push({ type: ch, start: i, end: i + 1, raw: ch });
      i += 1;
      continue;
    }

    if (ch === '"') {
      const start = i;
      i += 1;
      while (i < len) {
        const c = text[i];
        if (c === "\\") {
          i += 2;
          continue;
        }
        if (c === '"') {
          i += 1;
          break;
        }
        i += 1;
      }
      tokens.push({ type: "string", start, end: i, raw: text.slice(start, i) });
      continue;
    }

    if (ch === "-" || (ch >= "0" && ch <= "9")) {
      const start = i;
      i += 1;
      while (i < len) {
        const c = text[i];
        if ((c >= "0" && c <= "9") || c === "." || c === "e" || c === "E" || c === "+" || c === "-") {
          i += 1;
        } else {
          break;
        }
      }
      tokens.push({ type: "number", start, end: i, raw: text.slice(start, i) });
      continue;
    }

    if (ch >= "a" && ch <= "z") {
      const start = i;
      i += 1;
      while (i < len && text[i] >= "a" && text[i] <= "z") {
        i += 1;
      }
      tokens.push({ type: "literal", start, end: i, raw: text.slice(start, i) });
      continue;
    }

    throw new SyntaxError(`Unexpected token '${ch}' at position ${i}`);
  }

  return tokens;
}

function skipValue(tokens, pos) {
  const tok = tokens[pos];
  if (!tok) throw new SyntaxError("Unexpected end of JSON input");

  if (tok.type === "{") {
    let p = pos + 1;
    if (tokens[p] && tokens[p].type === "}") return p + 1;
    while (p < tokens.length) {
      p += 1; // key string
      p += 1; // ':'
      p = skipValue(tokens, p);
      if (tokens[p] && tokens[p].type === ",") {
        p += 1;
        continue;
      }
      if (tokens[p] && tokens[p].type === "}") {
        return p + 1;
      }
      throw new SyntaxError("Expected ',' or '}' in JSON object");
    }
    throw new SyntaxError("Unterminated JSON object");
  }

  if (tok.type === "[") {
    let p = pos + 1;
    if (tokens[p] && tokens[p].type === "]") return p + 1;
    while (p < tokens.length) {
      p = skipValue(tokens, p);
      if (tokens[p] && tokens[p].type === ",") {
        p += 1;
        continue;
      }
      if (tokens[p] && tokens[p].type === "]") {
        return p + 1;
      }
      throw new SyntaxError("Expected ',' or ']' in JSON array");
    }
    throw new SyntaxError("Unterminated JSON array");
  }

  return pos + 1;
}

/**
 * Pretty-print valid JSON while preserving every numeric literal character-for-character
 * (so 64-bit integers outside Number.MAX_SAFE_INTEGER are never rounded).
 */
export function formatJsonPreservingNumbers(text, indent = 2) {
  JSON.parse(text);
  const tokens = tokenizeJson(text);
  const step = " ".repeat(indent);

  function emit(pos, depth) {
    const tok = tokens[pos];
    if (tok.type === "{") {
      if (tokens[pos + 1] && tokens[pos + 1].type === "}") {
        return ["{}", pos + 2];
      }
      const pad = step.repeat(depth + 1);
      const closePad = step.repeat(depth);
      const parts = [];
      let p = pos + 1;
      while (p < tokens.length) {
        const keyRaw = tokens[p].raw;
        p += 2; // skip key and ':'
        const [valStr, nextP] = emit(p, depth + 1);
        parts.push(`${pad}${keyRaw}: ${valStr}`);
        p = nextP;
        if (tokens[p] && tokens[p].type === ",") {
          p += 1;
          continue;
        }
        if (tokens[p] && tokens[p].type === "}") {
          p += 1;
          break;
        }
      }
      return [`{\n${parts.join(",\n")}\n${closePad}}`, p];
    }

    if (tok.type === "[") {
      if (tokens[pos + 1] && tokens[pos + 1].type === "]") {
        return ["[]", pos + 2];
      }
      const pad = step.repeat(depth + 1);
      const closePad = step.repeat(depth);
      const parts = [];
      let p = pos + 1;
      while (p < tokens.length) {
        const [valStr, nextP] = emit(p, depth + 1);
        parts.push(`${pad}${valStr}`);
        p = nextP;
        if (tokens[p] && tokens[p].type === ",") {
          p += 1;
          continue;
        }
        if (tokens[p] && tokens[p].type === "]") {
          p += 1;
          break;
        }
      }
      return [`[\n${parts.join(",\n")}\n${closePad}]`, p];
    }

    return [tok.raw, pos + 1];
  }

  const [formatted] = emit(0, 0);
  return formatted;
}

/**
 * Split a JSON command object or array of command objects into exact raw JSON strings
 * without passing numeric fields through IEEE-754 float64.
 */
export function splitTopLevelCommands(text) {
  const parsed = JSON.parse(text);
  const tokens = tokenizeJson(text);

  if (Array.isArray(parsed)) {
    if (parsed.length === 0) return [];
    const out = [];
    let p = 1; // right after '['
    let idx = 0;
    while (p < tokens.length && tokens[p].type !== "]") {
      const endPos = skipValue(tokens, p);
      const rawJson = text.slice(tokens[p].start, tokens[endPos - 1].end);
      const item = parsed[idx];
      const action = item && typeof item === "object" && item.action ? String(item.action) : "command";
      out.push({ rawJson, action });
      idx += 1;
      p = endPos;
      if (tokens[p] && tokens[p].type === ",") {
        p += 1;
      }
    }
    return out;
  }

  const action = parsed && typeof parsed === "object" && parsed.action ? String(parsed.action) : "command";
  return [{ rawJson: text.trim(), action }];
}

const INTEGER_RE = /^-?(?:0|[1-9]\d*)$/;

/**
 * Parse JSON for display (e.g. Table inspector), preserving integers outside
 * Number.MIN_SAFE_INTEGER..Number.MAX_SAFE_INTEGER as BigInt.
 */
export function parseJsonForDisplay(text) {
  JSON.parse(text);
  const tokens = tokenizeJson(text);

  function build(pos) {
    const tok = tokens[pos];
    if (tok.type === "{") {
      const obj = {};
      let p = pos + 1;
      if (tokens[p] && tokens[p].type === "}") return [obj, p + 1];
      while (p < tokens.length) {
        const key = JSON.parse(tokens[p].raw);
        p += 2; // key and ':'
        const [val, nextP] = build(p);
        Object.defineProperty(obj, key, {
          value: val,
          enumerable: true,
          writable: true,
          configurable: true,
        });
        p = nextP;
        if (tokens[p] && tokens[p].type === ",") {
          p += 1;
          continue;
        }
        if (tokens[p] && tokens[p].type === "}") {
          return [obj, p + 1];
        }
      }
      return [obj, p];
    }

    if (tok.type === "[") {
      const arr = [];
      let p = pos + 1;
      if (tokens[p] && tokens[p].type === "]") return [arr, p + 1];
      while (p < tokens.length) {
        const [val, nextP] = build(p);
        arr.push(val);
        p = nextP;
        if (tokens[p] && tokens[p].type === ",") {
          p += 1;
          continue;
        }
        if (tokens[p] && tokens[p].type === "]") {
          return [arr, p + 1];
        }
      }
      return [arr, p];
    }

    if (tok.type === "string") {
      return [JSON.parse(tok.raw), pos + 1];
    }

    if (tok.type === "literal") {
      if (tok.raw === "true") return [true, pos + 1];
      if (tok.raw === "false") return [false, pos + 1];
      return [null, pos + 1];
    }

    if (tok.type === "number") {
      if (INTEGER_RE.test(tok.raw)) {
        const num = Number(tok.raw);
        if (Number.isSafeInteger(num)) {
          return [num, pos + 1];
        }
        return [BigInt(tok.raw), pos + 1];
      }
      return [Number(tok.raw), pos + 1];
    }

    throw new SyntaxError(`Unexpected token '${tok.raw}'`);
  }

  const [value] = build(0);
  return value;
}
