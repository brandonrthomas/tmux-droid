package dev.tmuxdroid

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration

/**
 * Turns `capture-pane -e` output into styled text. capture-pane only emits SGR (`ESC[...m`);
 * any other escape sequence is dropped.
 */
object Ansi {
    private val BASE16 = intArrayOf(
        0x000000, 0xcd3131, 0x0dbc79, 0xe5e510, 0x2472c8, 0xbc3fbc, 0x11a8cd, 0xe5e5e5,
        0x666666, 0xf14c4c, 0x23d18b, 0xf5f543, 0x3b8eea, 0xd670d6, 0x29b8db, 0xffffff,
    )

    private fun c256(n: Int): Color {
        if (n < 16) return Color(0xff000000.toInt() or BASE16[n])
        if (n < 232) {
            val i = n - 16
            val steps = intArrayOf(0, 95, 135, 175, 215, 255)
            return Color(steps[i / 36], steps[(i / 6) % 6], steps[i % 6])
        }
        val g = 8 + (n - 232) * 10
        return Color(g, g, g)
    }

    private data class Style(
        val fg: Color? = null, val bg: Color? = null, val bold: Boolean = false, val dim: Boolean = false,
        val italic: Boolean = false, val underline: Boolean = false, val reverse: Boolean = false,
    ) {
        fun span(defaultFg: Color, defaultBg: Color): SpanStyle {
            var f = fg ?: defaultFg
            var b = bg
            if (reverse) {
                b = fg ?: defaultFg
                f = bg ?: defaultBg
            }
            if (dim) f = f.copy(alpha = 0.6f)
            return SpanStyle(
                color = f,
                background = b ?: Color.Unspecified,
                fontWeight = if (bold) FontWeight.Bold else null,
                fontStyle = if (italic) FontStyle.Italic else null,
                textDecoration = if (underline) TextDecoration.Underline else null,
            )
        }
    }

    fun toAnnotated(text: String, defaultFg: Color, defaultBg: Color): AnnotatedString = buildAnnotatedString {
        var style = Style()
        val chunk = StringBuilder()
        fun flush() {
            if (chunk.isEmpty()) return
            if (style == Style()) append(chunk.toString())
            else {
                pushStyle(style.span(defaultFg, defaultBg))
                append(chunk.toString())
                pop()
            }
            chunk.clear()
        }

        var link: Pair<String, Int>? = null  // an open OSC 8 hyperlink: its URL and where its text starts
        var i = 0
        while (i < text.length) {
            val ch = text[i]
            if (ch != '\u001b') {
                chunk.append(ch)
                i++
                continue
            }
            // ESC [ params final
            if (i + 1 < text.length && text[i + 1] == '[') {
                var j = i + 2
                while (j < text.length && text[j] !in '@'..'~') j++
                if (j >= text.length) break
                if (text[j] == 'm') {
                    flush()
                    style = applySgr(style, text.substring(i + 2, j))
                }
                i = j + 1
            } else if (i + 1 < text.length && text[i + 1] == ']') {
                // OSC (ESC ] … BEL or ESC \), e.g. an OSC 8 hyperlink ("ESC]8;id=x;https://…ESC\"), which
                // capture-pane -e keeps: drop it, keeping the link's visible text that follows.
                var j = i + 2
                while (j < text.length && text[j] != '\u0007' && !(text[j] == '\u001b' && j + 1 < text.length && text[j + 1] == '\\')) j++
                val body = text.substring(i + 2, minOf(j, text.length))
                if (body.startsWith("8;")) {  // OSC 8: "8;params;URL" opens a link, "8;;" closes it
                    flush()
                    val url = body.substringAfter(';').substringAfter(';')
                    link?.let { (u, start) -> if (length > start) addLink(linkTo(u), start, length) }
                    // Only a web or file link becomes tappable; the text shows either way.
                    link = if (isWebUrl(url) || isFileLink(url)) url to length else null
                }
                i = if (j < text.length && text[j] == '\u0007') j + 1 else j + 2
            } else {
                i += 2
            }
        }
        flush()
        link?.let { (u, start) -> if (length > start) addLink(linkTo(u), start, length) }
    }

    private fun applySgr(start: Style, params: String): Style {
        var s = start
        val p = if (params.isEmpty()) listOf(0) else params.split(';', ':').map { it.toIntOrNull() ?: 0 }
        var k = 0
        while (k < p.size) {
            when (val n = p[k]) {
                0 -> s = Style()
                1 -> s = s.copy(bold = true)
                2 -> s = s.copy(dim = true)
                3 -> s = s.copy(italic = true)
                4 -> s = s.copy(underline = true)
                7 -> s = s.copy(reverse = true)
                22 -> s = s.copy(bold = false, dim = false)
                23 -> s = s.copy(italic = false)
                24 -> s = s.copy(underline = false)
                27 -> s = s.copy(reverse = false)
                in 30..37 -> s = s.copy(fg = c256(n - 30))
                39 -> s = s.copy(fg = null)
                in 40..47 -> s = s.copy(bg = c256(n - 40))
                49 -> s = s.copy(bg = null)
                in 90..97 -> s = s.copy(fg = c256(n - 90 + 8))
                in 100..107 -> s = s.copy(bg = c256(n - 100 + 8))
                38, 48 -> {
                    val color: Color? = when (p.getOrNull(k + 1)) {
                        5 -> p.getOrNull(k + 2)?.let { c256(it.coerceIn(0, 255)) }.also { k += 2 }
                        2 -> if (k + 4 < p.size) Color(p[k + 2], p[k + 3], p[k + 4]).also { k += 4 } else null
                        else -> null
                    }
                    s = if (n == 38) s.copy(fg = color) else s.copy(bg = color)
                }
            }
            k++
        }
        return s
    }

    fun strip(text: String): String =
        text.replace(Regex("\u001b\\][^\u0007\u001b]*(\u0007|\u001b\\\\)|\u001b\\[[0-?]*[ -/]*[@-~]"), "")
}
