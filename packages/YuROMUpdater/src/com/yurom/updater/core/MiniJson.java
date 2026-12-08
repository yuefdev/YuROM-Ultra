// SPDX-License-Identifier: GPL-3.0-or-later
package com.yurom.updater.core;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal zero-dependency RFC 8259 JSON parser so core OTA modules
 * compile and run identically on Android and on the host JVM without android.jar stubs.
 */
public final class MiniJson {
    private final String src;
    private final int len;
    private int pos;

    private MiniJson(String src) {
        this.src = src;
        this.len = src.length();
        this.pos = 0;
    }

    public static Object parse(String text) {
        if (text == null) {
            throw new IllegalArgumentException("JSON input is null");
        }
        MiniJson parser = new MiniJson(text);
        parser.skipWs();
        Object value = parser.parseValue();
        parser.skipWs();
        if (parser.pos != parser.len) {
            throw new IllegalArgumentException("Trailing content at position " + parser.pos);
        }
        return value;
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> parseObject(String text) {
        Object val = parse(text);
        if (!(val instanceof Map)) {
            throw new IllegalArgumentException("Expected JSON object at root");
        }
        return (Map<String, Object>) val;
    }

    @SuppressWarnings("unchecked")
    public static List<Object> parseArray(String text) {
        Object val = parse(text);
        if (!(val instanceof List)) {
            throw new IllegalArgumentException("Expected JSON array at root");
        }
        return (List<Object>) val;
    }

    private void skipWs() {
        while (pos < len) {
            char c = src.charAt(pos);
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
                pos++;
            } else {
                break;
            }
        }
    }

    private Object parseValue() {
        skipWs();
        if (pos >= len) {
            throw new IllegalArgumentException("Unexpected end of JSON");
        }
        char c = src.charAt(pos);
        switch (c) {
            case '{': return parseObj();
            case '[': return parseArr();
            case '"': return parseStr();
            case 't': return parseLiteral("true", Boolean.TRUE);
            case 'f': return parseLiteral("false", Boolean.FALSE);
            case 'n': return parseLiteral("null", null);
            default:
                if (c == '-' || (c >= '0' && c <= '9')) {
                    return parseNum();
                }
                throw new IllegalArgumentException("Unexpected char '" + c + "' at " + pos);
        }
    }

    private Map<String, Object> parseObj() {
        pos++; // '{'
        Map<String, Object> map = new LinkedHashMap<>();
        skipWs();
        if (pos < len && src.charAt(pos) == '}') {
            pos++;
            return map;
        }
        while (true) {
            skipWs();
            if (pos >= len || src.charAt(pos) != '"') {
                throw new IllegalArgumentException("Expected string key at " + pos);
            }
            String key = parseStr();
            skipWs();
            if (pos >= len || src.charAt(pos) != ':') {
                throw new IllegalArgumentException("Expected ':' at " + pos);
            }
            pos++;
            Object val = parseValue();
            map.put(key, val);
            skipWs();
            if (pos >= len) {
                throw new IllegalArgumentException("Unterminated JSON object");
            }
            char next = src.charAt(pos++);
            if (next == '}') {
                return map;
            }
            if (next != ',') {
                throw new IllegalArgumentException("Expected ',' or '}' at " + (pos - 1));
            }
        }
    }

    private List<Object> parseArr() {
        pos++; // '['
        List<Object> list = new ArrayList<>();
        skipWs();
        if (pos < len && src.charAt(pos) == ']') {
            pos++;
            return list;
        }
        while (true) {
            list.add(parseValue());
            skipWs();
            if (pos >= len) {
                throw new IllegalArgumentException("Unterminated JSON array");
            }
            char next = src.charAt(pos++);
            if (next == ']') {
                return list;
            }
            if (next != ',') {
                throw new IllegalArgumentException("Expected ',' or ']' at " + (pos - 1));
            }
        }
    }

    private String parseStr() {
        pos++; // '"'
        StringBuilder sb = new StringBuilder();
        while (pos < len) {
            char c = src.charAt(pos++);
            if (c == '"') {
                return sb.toString();
            }
            if (c == '\\') {
                if (pos >= len) {
                    throw new IllegalArgumentException("Unterminated escape sequence");
                }
                char esc = src.charAt(pos++);
                switch (esc) {
                    case '"': sb.append('"'); break;
                    case '\\': sb.append('\\'); break;
                    case '/': sb.append('/'); break;
                    case 'b': sb.append('\b'); break;
                    case 'f': sb.append('\f'); break;
                    case 'n': sb.append('\n'); break;
                    case 'r': sb.append('\r'); break;
                    case 't': sb.append('\t'); break;
                    case 'u':
                        if (pos + 4 > len) {
                            throw new IllegalArgumentException("Incomplete unicode escape at " + pos);
                        }
                        String hex = src.substring(pos, pos + 4);
                        pos += 4;
                        sb.append((char) Integer.parseInt(hex, 16));
                        break;
                    default:
                        throw new IllegalArgumentException("Invalid escape '\\" + esc + "' at " + (pos - 1));
                }
            } else if (c < 0x20) {
                throw new IllegalArgumentException("Unescaped control char at " + (pos - 1));
            } else {
                sb.append(c);
            }
        }
        throw new IllegalArgumentException("Unterminated JSON string");
    }

    private Object parseLiteral(String literal, Object value) {
        if (!src.startsWith(literal, pos)) {
            throw new IllegalArgumentException("Invalid literal at " + pos);
        }
        pos += literal.length();
        return value;
    }

    private Number parseNum() {
        int start = pos;
        if (src.charAt(pos) == '-') {
            pos++;
        }
        if (pos >= len) {
            throw new IllegalArgumentException("Invalid number at " + start);
        }
        if (src.charAt(pos) == '0') {
            pos++;
        } else if (src.charAt(pos) >= '1' && src.charAt(pos) <= '9') {
            while (pos < len && src.charAt(pos) >= '0' && src.charAt(pos) <= '9') {
                pos++;
            }
        } else {
            throw new IllegalArgumentException("Invalid number digit at " + pos);
        }
        boolean isFloat = false;
        if (pos < len && src.charAt(pos) == '.') {
            isFloat = true;
            pos++;
            int fracStart = pos;
            while (pos < len && src.charAt(pos) >= '0' && src.charAt(pos) <= '9') {
                pos++;
            }
            if (pos == fracStart) {
                throw new IllegalArgumentException("Empty fraction at " + pos);
            }
        }
        if (pos < len && (src.charAt(pos) == 'e' || src.charAt(pos) == 'E')) {
            isFloat = true;
            pos++;
            if (pos < len && (src.charAt(pos) == '+' || src.charAt(pos) == '-')) {
                pos++;
            }
            int expStart = pos;
            while (pos < len && src.charAt(pos) >= '0' && src.charAt(pos) <= '9') {
                pos++;
            }
            if (pos == expStart) {
                throw new IllegalArgumentException("Empty exponent at " + pos);
            }
        }
        String raw = src.substring(start, pos);
        if (isFloat) {
            return Double.valueOf(Double.parseDouble(raw));
        }
        return Long.valueOf(Long.parseLong(raw));
    }

    public static String optString(Map<String, Object> map, String key, String def) {
        if (map == null) return def;
        Object v = map.get(key);
        return v instanceof String ? (String) v : def;
    }

    public static String reqString(Map<String, Object> map, String key) {
        String s = optString(map, key, null);
        if (s == null || s.trim().isEmpty()) {
            throw new IllegalArgumentException("Missing required string field: " + key);
        }
        return s;
    }

    public static long optLong(Map<String, Object> map, String key, long def) {
        if (map == null) return def;
        Object v = map.get(key);
        if (v instanceof Number) return ((Number) v).longValue();
        if (v instanceof String) {
            try { return Long.parseLong(((String) v).trim()); } catch (NumberFormatException ignored) {}
        }
        return def;
    }

    public static int optInt(Map<String, Object> map, String key, int def) {
        return (int) optLong(map, key, def);
    }

    public static boolean optBoolean(Map<String, Object> map, String key, boolean def) {
        if (map == null) return def;
        Object v = map.get(key);
        if (v instanceof Boolean) return (Boolean) v;
        return def;
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> optObject(Map<String, Object> map, String key) {
        if (map == null) return null;
        Object v = map.get(key);
        return v instanceof Map ? (Map<String, Object>) v : null;
    }

    @SuppressWarnings("unchecked")
    public static List<Object> optArray(Map<String, Object> map, String key) {
        if (map == null) return null;
        Object v = map.get(key);
        return v instanceof List ? (List<Object>) v : null;
    }

    public static List<String> optStringList(Map<String, Object> map, String key) {
        List<String> out = new ArrayList<>();
        List<Object> raw = optArray(map, key);
        if (raw != null) {
            for (Object item : raw) {
                if (item instanceof String) {
                    String s = ((String) item).trim();
                    if (!s.isEmpty()) out.add(s);
                }
            }
        }
        return out;
    }
}
