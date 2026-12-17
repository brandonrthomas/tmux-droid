package dev.tmuxdroid

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AnsiTest {
    private val fg = Color.White
    private val bg = Color.Black
    private val esc = "\u001b"

    private fun parse(s: String): AnnotatedString = Ansi.toAnnotated(s, fg, bg)

    /** The only span, with its range checked. */
    private fun AnnotatedString.single(start: Int, end: Int): SpanStyle {
        assertEquals("span count", 1, spanStyles.size)
        val r = spanStyles[0]
        assertEquals("span start", start, r.start)
        assertEquals("span end", end, r.end)
        return r.item
    }

    // ---- strip ----

    @Test fun `strip removes SGR sequences`() =
        assertEquals("red plain", Ansi.strip("$esc[1;31mred$esc[0m plain"))

    @Test fun `strip removes other CSI sequences`() =
        assertEquals("ab", Ansi.strip("a$esc[2K$esc[?25lb$esc[10;5H"))

    @Test fun `strip leaves text without escapes alone`() =
        assertEquals("just text ❯ π", Ansi.strip("just text ❯ π"))

    // ---- toAnnotated: plain text ----

    @Test fun `text without escapes passes through with no spans`() {
        val a = parse("hello world")
        assertEquals("hello world", a.text)
        assertTrue(a.spanStyles.isEmpty())
    }

    @Test fun `default style after reset adds no span`() {
        val a = parse("$esc[0mplain$esc[m")
        assertEquals("plain", a.text)
        assertTrue(a.spanStyles.isEmpty())
    }

    // ---- colours ----

    @Test fun `16-colour foreground`() {
        val a = parse("$esc[31mred")
        assertEquals("red", a.text)
        val s = a.single(0, 3)
        assertEquals(Color(0xFFCD3131), s.color)
        assertEquals(Color.Unspecified, s.background)
    }

    @Test fun `bright foreground uses the upper 8 colours`() =
        assertEquals(Color(0xFFF14C4C), parse("$esc[91mx").single(0, 1).color)

    @Test fun `16-colour background keeps the default foreground`() {
        val s = parse("$esc[42mx").single(0, 1)
        assertEquals(Color(0xFF0DBC79), s.background)
        assertEquals(fg, s.color)
    }

    @Test fun `256-colour cube`() =
        assertEquals(Color(255, 0, 0), parse("$esc[38;5;196mx").single(0, 1).color)

    @Test fun `256-colour greyscale ramp`() {
        assertEquals(Color(8, 8, 8), parse("$esc[38;5;232mx").single(0, 1).color)
        assertEquals(Color(238, 238, 238), parse("$esc[38;5;255mx").single(0, 1).color)
    }

    @Test fun `256-colour index below 16 maps to the base palette`() =
        assertEquals(Color(0xFF2472C8), parse("$esc[38;5;4mx").single(0, 1).color)

    @Test fun `256-colour with colon separators`() =
        assertEquals(Color(255, 0, 0), parse("$esc[38:5:196mx").single(0, 1).color)

    @Test fun `truecolour foreground and background`() {
        val s = parse("$esc[38;2;10;20;30;48;2;40;50;60mx").single(0, 1)
        assertEquals(Color(10, 20, 30), s.color)
        assertEquals(Color(40, 50, 60), s.background)
    }

    @Test fun `39 and 49 restore default colours`() {
        val a = parse("$esc[31;41ma$esc[39;49mb")
        assertEquals("ab", a.text)
        a.single(0, 1)
    }

    // ---- attributes ----

    @Test fun `bold`() {
        val s = parse("$esc[1mB").single(0, 1)
        assertEquals(FontWeight.Bold, s.fontWeight)
        assertEquals(fg, s.color)
    }

    @Test fun `italic and underline`() {
        val s = parse("$esc[3;4mx").single(0, 1)
        assertEquals(FontStyle.Italic, s.fontStyle)
        assertEquals(TextDecoration.Underline, s.textDecoration)
    }

    @Test fun `22 ends bold`() {
        val a = parse("$esc[1mB$esc[22mn")
        assertEquals("Bn", a.text)
        a.single(0, 1)
    }

    @Test fun `dim lowers the foreground alpha`() =
        assertEquals(0.6f, parse("$esc[2mx").single(0, 1).color.alpha, 0.01f)

    @Test fun `reverse swaps default colours`() {
        val s = parse("$esc[7mx").single(0, 1)
        assertEquals(bg, s.color)
        assertEquals(fg, s.background)
    }

    @Test fun `reset ends the styled run`() {
        val a = parse("$esc[1;31mred$esc[0m plain")
        assertEquals("red plain", a.text)
        val s = a.single(0, 3)
        assertEquals(FontWeight.Bold, s.fontWeight)
        assertEquals(Color(0xFFCD3131), s.color)
    }

    @Test fun `consecutive styles make separate spans`() {
        val a = parse("$esc[31ma$esc[32mb")
        assertEquals("ab", a.text)
        assertEquals(listOf(0 to 1, 1 to 2), a.spanStyles.map { it.start to it.end })
        assertEquals(Color(0xFF0DBC79), a.spanStyles[1].item.color)
    }

    // ---- malformed input ----

    @Test fun `non-SGR CSI is dropped`() {
        val a = parse("a$esc[2Kb")
        assertEquals("ab", a.text)
        assertTrue(a.spanStyles.isEmpty())
    }

    @Test fun `unterminated escape at the end drops the rest`() {
        val a = parse("abc$esc[31")
        assertEquals("abc", a.text)
        assertTrue(a.spanStyles.isEmpty())
    }

    @Test fun `lone escape and two-byte escapes are dropped`() {
        assertEquals("a", parse("a$esc").text)
        assertEquals("ab", parse("a${esc}7b").text)
    }

    @Test fun `256-colour without an index gives no colour`() {
        val a = parse("$esc[38;5mx")
        assertEquals("x", a.text)
        assertTrue(a.spanStyles.isEmpty())
    }

    @Test fun `truecolour with too few components gives no colour`() {
        // Current behaviour, pinned: the short 38;2 gets no colour, but its leftover params are then read
        // as SGR codes, so the "2"s turn on dim. xterm would ignore them; not changed here.
        val a = parse("$esc[38;2;1;2mx")
        assertEquals("x", a.text)
        val s = a.single(0, 1)
        assertEquals(fg.copy(alpha = 0.6f), s.color)
    }

    @Test fun `out-of-range 256 index is clamped`() =
        assertEquals(Color(238, 238, 238), parse("$esc[38;5;999mx").single(0, 1).color)

    @Test fun `a non-numeric SGR param counts as reset`() {
        val a = parse("$esc[1mB$esc[?1mn")
        assertEquals("Bn", a.text)
        assertEquals(FontWeight.Bold, a.single(0, 1).fontWeight)
    }

    @Test fun `a non-SGR CSI keeps the current style`() {
        val a = parse("$esc[1mB$esc[2Kn")
        assertEquals("Bn", a.text)
        assertEquals(FontWeight.Bold, a.single(0, 2).fontWeight)
    }

    @Test fun osc8HyperlinkIsDroppedKeepingItsText() {
        val s = "a \u001b]8;id=k7gwrv;https://claude.ai/x\u001b\\link\u001b]8;;\u001b\\ b \u001b]0;title\u0007c"
        assertEquals("a link b c", Ansi.toAnnotated(s, Color.White, Color.Black).text)
        assertEquals("a link b c", Ansi.strip(s))
    }

    @Test fun osc8HyperlinkBecomesALinkOnItsText() {
        val s = "go \u001b]8;id=1;https://claude.ai/x\u001b\\here\u001b]8;;\u001b\\ now"
        val a = Ansi.toAnnotated(s, Color.White, Color.Black)
        val links = a.getLinkAnnotations(0, a.length)
        assertEquals(1, links.size)
        assertEquals("here", a.text.substring(links[0].start, links[0].end))
        assertEquals("https://claude.ai/x", (links[0].item as androidx.compose.ui.text.LinkAnnotation.Url).url)
    }

    @Test fun osc8OtherSchemeKeepsItsTextWithoutALink() {
        val s = "open \u001b]8;;mailto:a@b.c\u001b\\this\u001b]8;;\u001b\\ or \u001b]8;;intent://x#Intent;end\u0007that\u001b]8;;\u0007"
        val a = Ansi.toAnnotated(s, Color.White, Color.Black)
        assertEquals("open this or that", a.text)
        assertEquals(0, a.getLinkAnnotations(0, a.length).size)
    }

    @Test fun osc8FileLinkBecomesALink() {  // opened by the app (Hub.openFileLink), not handed to Android
        val s = "see \u001b]8;;file:///home/u/notes.md\u001b\\notes.md\u001b]8;;\u001b\\ ok"
        val links = Ansi.toAnnotated(s, Color.White, Color.Black).let { it.getLinkAnnotations(0, it.length) }
        assertEquals(listOf("file:///home/u/notes.md"), links.map { (it.item as androidx.compose.ui.text.LinkAnnotation.Url).url })
    }
}
