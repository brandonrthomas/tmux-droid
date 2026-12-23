package dev.tmuxdroid

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextLinkStyles
import com.mikepenz.markdown.annotator.DefaultAnnotatorSettings
import com.mikepenz.markdown.annotator.buildMarkdownAnnotatedString
import com.mikepenz.markdown.model.markdownAnnotator
import org.intellij.markdown.flavours.gfm.GFMFlavourDescriptor
import org.intellij.markdown.parser.MarkdownParser

class UpsertTest {
    private fun msg(uuid: String, text: String = uuid) = Msg(uuid = uuid, role = "assistant", kind = "text", text = text)

    @Test fun `new messages append`() {
        val out = upsert(listOf(msg("a")), listOf(msg("b"), msg("c")))
        assertEquals(listOf("a", "b", "c"), out.map { it.uuid })
    }

    @Test fun `empty current list takes the batch as is`() =
        assertEquals(listOf("x", "y"), upsert(emptyList(), listOf(msg("x"), msg("y"))).map { it.uuid })

    @Test fun `same uuid replaces in place`() {
        val out = upsert(listOf(msg("a"), msg("b", "old"), msg("c")), listOf(msg("b", "new")))
        assertEquals(listOf("a", "b", "c"), out.map { it.uuid })
        assertEquals("new", out[1].text)
    }

    @Test fun `mixed batch replaces and appends`() {
        val out = upsert(listOf(msg("a", "a1"), msg("b")), listOf(msg("c"), msg("a", "a2"), msg("d")))
        assertEquals(listOf("a", "b", "c", "d"), out.map { it.uuid })
        assertEquals("a2", out[0].text)
    }

    @Test fun `a uuid twice in one batch keeps one entry with the later version`() {
        val out = upsert(emptyList(), listOf(msg("a", "first"), msg("a", "second")))
        assertEquals(1, out.size)
        assertEquals("second", out[0].text)
    }

    @Test fun `the input list is not modified`() {
        val cur = listOf(msg("a"))
        upsert(cur, listOf(msg("a", "changed"), msg("b")))
        assertEquals(listOf(msg("a")), cur)
    }
}

class ScrollbackTest {
    @Test fun `lines of null or empty text is empty`() {
        assertEquals(emptyList<String>(), lines(null))
        assertEquals(emptyList<String>(), lines(""))
    }

    @Test fun `lines drops one trailing newline`() {
        assertEquals(listOf("a", "b"), lines("a\nb\n"))
        assertEquals(listOf("a", "b"), lines("a\nb"))
    }

    @Test fun `lines keeps blank lines inside the text`() {
        assertEquals(listOf("a", "", "b"), lines("a\n\nb"))
        assertEquals(listOf(""), lines("\n"))
    }

    private fun sb(lines: List<String>, start: Long = 0) = Scrollback(epoch = 1, start = start, lines = lines)

    @Test fun `reset replaces with the history lines`() =
        assertEquals(Scrollback(7, 0, listOf("x", "y")), scrollbackReset("x\ny\n", 7))

    @Test fun `reset with no history clears`() =
        assertEquals(emptyList<String>(), scrollbackReset(null, 1).lines)

    @Test fun `reset keeps only the newest SCROLLBACK_MAX lines`() {
        val text = (1..SCROLLBACK_MAX + 5).joinToString("\n") { "l$it" }
        val out = scrollbackReset(text, 1)
        assertEquals(SCROLLBACK_MAX, out.lines.size)
        assertEquals(0L, out.start)
        assertEquals("l6", out.lines.first())
        assertEquals("l${SCROLLBACK_MAX + 5}", out.lines.last())
    }

    @Test fun `append adds after the current lines`() =
        assertEquals(sb(listOf("a", "b", "c")), scrollbackAppend(sb(listOf("a")), "b\nc\n"))

    @Test fun `append of nothing leaves the lines unchanged`() {
        assertEquals(sb(listOf("a")), scrollbackAppend(sb(listOf("a")), null))
        assertEquals(sb(listOf("a")), scrollbackAppend(sb(listOf("a")), ""))
    }

    @Test fun `append past SCROLLBACK_MAX drops whole chunks from the front`() {
        val cur = sb((1..SCROLLBACK_MAX).map { "old$it" })
        val out = scrollbackAppend(cur, "new1\nnew2")
        // Two lines over: the first whole chunk goes, so the start stays on a chunk boundary.
        assertEquals(SCROLLBACK_CHUNK.toLong(), out.start)
        assertEquals(SCROLLBACK_MAX - SCROLLBACK_CHUNK + 2, out.lines.size)
        assertEquals("old${SCROLLBACK_CHUNK + 1}", out.lines.first())
        assertEquals(listOf("new1", "new2"), out.lines.takeLast(2))
        assertEquals(cur.end + 2, out.end)
        assertEquals(1, out.epoch)
    }

    @Test fun `the size never exceeds SCROLLBACK_MAX and the start stays aligned`() {
        var s = sb(emptyList())
        for (i in 1..50) {
            s = scrollbackAppend(s, (1..137).joinToString("\n") { "x" })
            assertTrue(s.lines.size <= SCROLLBACK_MAX)
            assertEquals(0L, s.start % SCROLLBACK_CHUNK)
            assertEquals(i * 137L, s.end)
        }
    }

    @Test fun `chunks follow absolute line numbers`() {
        val s = sb((0 until 450).map { "l$it" })
        val c = scrollbackChunks(s)
        assertEquals(listOf(0L, 1L, 2L), c.map { it.first })
        assertEquals(listOf(200, 200, 50), c.map { it.second.size })
        assertEquals("l200", c[1].second.first())
    }

    @Test fun `an append only changes the last chunk, a trim only removes the first`() {
        val before = scrollbackChunks(sb((0 until SCROLLBACK_MAX).map { "l$it" }))
        val grown = scrollbackChunks(scrollbackAppend(sb((0 until SCROLLBACK_MAX - 10).map { "l$it" }), "a\nb"))
        assertEquals(before.dropLast(1), grown.dropLast(1))
        val trimmed = scrollbackChunks(scrollbackAppend(sb((0 until SCROLLBACK_MAX).map { "l$it" }), "z"))
        assertEquals(before.drop(1), trimmed.dropLast(1))
        assertEquals(listOf("z"), trimmed.last().second)
    }

    @Test fun `an unaligned start gets a partial first chunk`() {
        val c = scrollbackChunks(sb(listOf("a", "b", "c"), start = 199))
        assertEquals(listOf(0L to listOf("a"), 1L to listOf("b", "c")), c)
    }
}

class ChatListTest {
    private fun msg(uuid: String, text: String = uuid) = Msg(uuid = uuid, role = "assistant", kind = "text", text = text)

    @Test fun `upsert keeps messages with a blank uuid apart`() {
        val out = upsert(listOf(msg("", "x")), listOf(msg("", "y"), msg("a")))
        assertEquals(listOf("x", "y", "a"), out.map { it.text })
    }

    @Test fun `older messages go in front, without repeats`() {
        val out = prependOlder(listOf(msg("c"), msg("d")), listOf(msg("a"), msg("b"), msg("a"), msg("c")))
        assertEquals(listOf("a", "b", "c", "d"), out.map { it.uuid })
    }

    @Test fun `keys are unique for blank and repeated uuids`() {
        val keys = msgKeys(listOf(msg("a"), msg(""), msg("a"), msg("")))
        assertEquals(listOf("m:a", "i:1", "i:2", "i:3"), keys)
        assertEquals(keys.size, keys.toSet().size)
    }

    @Test fun `search hits merge best first, one per pane`() {
        fun hit(server: String, pane: String, n: Int) = SearchHit(server, SearchResult(pane, n))
        val out = mergeHits(listOf(hit("a", "%1", 2)), listOf(hit("b", "%1", 5), hit("a", "%1", 3), hit("b", "%2", 1)))
        assertEquals(listOf(hit("b", "%1", 5), hit("a", "%1", 3), hit("b", "%2", 1)), out)
    }
}

class OfflineQueueTest {
    private fun q(op: String, at: Long) = QueuedInput(op, at, "{}")

    @Test fun `only send is queueable`() {
        assertTrue(queueable("send"))
        for (op in listOf("keys", "type", "wheel")) assertFalse(queueable(op))
    }

    @Test fun `fresh sends replay in order, old ones are dropped`() {
        val now = 1_000_000L
        val items = listOf(q("send", now - 120_000), q("send", now - 30_000), q("send", now - OFFLINE_MAX_AGE_MS), q("send", now))
        val (keep, dropped) = replayable(items, now)
        assertEquals(listOf(items[1], items[2], items[3]), keep)
        assertEquals(1, dropped)
    }

    @Test fun `keys, typing and wheel never replay`() {
        val now = 5_000L
        val (keep, dropped) = replayable(listOf(q("keys", now), q("type", now), q("wheel", now), q("send", now)), now)
        assertEquals(listOf("send"), keep.map { it.op })
        assertEquals(3, dropped)
    }

    @Test fun `notes say what was dropped`() {
        assertNull(droppedNote(0, 0))
        assertEquals("1 queued input dropped: too old", droppedNote(1, 0))
        assertEquals("2 queued inputs dropped: too old; 3 key inputs not sent: not connected", droppedNote(2, 3))
    }
}

class ImageSizeTest {
    @Test fun `sampling keeps the long side at or above the limit`() {
        assertEquals(1, sampleSize(1600, 900, 1600))
        assertEquals(1, sampleSize(3199, 1000, 1600))
        assertEquals(2, sampleSize(3200, 1000, 1600))
        assertEquals(4, sampleSize(1000, 6400, 1600))
        assertEquals(1, sampleSize(100, 100, 1600))
    }

    @Test fun `fit scales the long side down to the limit`() {
        assertEquals(1600 to 500, fitWithin(3199, 1000, 1600))
        assertEquals(800 to 1600, fitWithin(1000, 2000, 1600))
        assertEquals(1600 to 900, fitWithin(1600, 900, 1600))
        assertEquals(1 to 2048, fitWithin(1, 100_000, 2048))
    }

    @Test fun `sampling then fitting never exceeds the limit`() {
        for ((w, h) in listOf(3199 to 3199, 4032 to 3024, 12000 to 50, 1601 to 1601)) {
            val s = sampleSize(w, h, 1600)
            val (fw, fh) = fitWithin(w / s, h / s, 1600)
            assertTrue("$w×$h → $fw×$fh", maxOf(fw, fh) <= 1600)
        }
    }
}

class KeyModifierTest {
    @Test fun `no modifier sends the key unchanged`() {
        assertEquals("r", modifiedKey("r", ctrl = false, alt = false))
        assertEquals("Enter", modifiedKey("Enter", ctrl = false, alt = false))
    }

    @Test fun `chip keys pass through unmodified`() {
        for (k in listOf("Escape", "Up", "BSpace", "PPage", "BTab", "1", "y")) assertEquals(k, modifiedKey(k, ctrl = false, alt = false))
    }

    @Test fun `ctrl prefixes C-`() = assertEquals("C-r", modifiedKey("r", ctrl = true, alt = false))

    @Test fun `alt prefixes M-`() = assertEquals("M-x", modifiedKey("x", ctrl = false, alt = true))

    @Test fun `ctrl and alt compose as C-M-`() = assertEquals("C-M-x", modifiedKey("x", ctrl = true, alt = true))

    @Test fun `named keys take modifiers too`() = assertEquals("C-Enter", modifiedKey("Enter", ctrl = true, alt = false))

    @Test fun `the ^C chip is already C-c`() {
        assertEquals("C-c", modifiedKey("C-c", ctrl = false, alt = false))
        assertEquals("C-c", modifiedKey("C-c", ctrl = true, alt = false))
        assertEquals("C-M-c", modifiedKey("C-c", ctrl = false, alt = true))
    }

    @Test fun `space maps to Space`() {
        assertEquals("Space", charKey(' '))
        assertEquals("a", charKey('a'))
    }

    @Test fun `send with ctrl turns each character into a modified key`() =
        assertEquals(listOf("C-a", "C-Space", "C-b"), modifiedSendKeys("a b", ctrl = true, alt = false))

    @Test fun `send with alt and an empty box sends a modified Enter`() =
        assertEquals(listOf("M-Enter"), modifiedSendKeys("", ctrl = false, alt = true))
}

class SendActionTest {
    private fun act(draft: String = "", live: Boolean = false, ctrl: Boolean = false, alt: Boolean = false, images: Boolean = false) =
        sendAction(draft, live, ctrl, alt, images)

    @Test fun `text is sent with Enter`() = assertEquals(SendAction.Text("ls"), act("ls"))

    @Test fun `an empty box is a bare Enter`() = assertEquals(SendAction.Keys(listOf("Enter")), act())

    @Test fun `live mode sends Enter, with the latched modifiers`() {
        assertEquals(SendAction.Keys(listOf("Enter")), act("ignored", live = true))
        assertEquals(SendAction.Keys(listOf("C-Enter")), act(live = true, ctrl = true))
        assertEquals(SendAction.Keys(listOf("C-Enter")), act(live = true, ctrl = true, images = true))
    }

    @Test fun `modifiers turn the draft into keys, before images`() {
        assertEquals(SendAction.Keys(listOf("C-r")), act("r", ctrl = true, images = true))
        assertEquals(SendAction.Keys(listOf("M-Enter")), act(alt = true))
    }

    @Test fun `queued images go with the text, also an empty one`() {
        assertEquals(SendAction.WithImages("look"), act("look", images = true))
        assertEquals(SendAction.WithImages(""), act(images = true))
    }

    @Test fun `send is off only for an empty plain box under a menu`() {
        assertFalse(sendEnabled("", live = false, ctrl = false, alt = false, promptShown = true))
        assertTrue(sendEnabled("1", live = false, ctrl = false, alt = false, promptShown = true))
        assertTrue(sendEnabled("", live = true, ctrl = false, alt = false, promptShown = true))
        assertTrue(sendEnabled("", live = false, ctrl = true, alt = false, promptShown = true))
        assertTrue(sendEnabled("", live = false, ctrl = false, alt = false, promptShown = false))
    }
}

class PromptKeysTest {
    @Test fun `an option with keys sends them`() =
        assertEquals(listOf("Down", "Enter"), promptKeys(PromptOption(key = "", label = "medium", keys = listOf("Down", "Enter"))))

    @Test fun `an option without keys sends its digit`() =
        assertEquals(listOf("2"), promptKeys(PromptOption(key = "2", label = "Yes, and don't ask again")))
}

class ServerFormTest {
    private fun err(name: String = "alpha", host: String = "example-host", user: String = "user", port: String = "22",
                    taken: Set<String> = setOf("beta")) = serverFormError(name, host, user, port, taken)

    @Test fun `a valid form has no error`() = assertNull(err())

    @Test fun `host and name are checked trimmed`() = assertNull(err(name = " alpha ", host = " example-host "))

    @Test fun `blank name`() = assertEquals("Name is required", err(name = "  "))

    @Test fun `duplicate name, compared trimmed`() =
        assertEquals("A server named \"beta\" exists", err(name = " beta "))

    @Test fun `slash in name`() = assertEquals("Name can't contain /", err(name = "a/b"))

    @Test fun `blank host`() = assertEquals("Host is required", err(host = ""))

    @Test fun `host with a space`() = assertEquals("Host can't contain spaces", err(host = "example host"))

    @Test fun `blank user`() = assertEquals("User is required", err(user = " "))

    @Test fun `port out of range or not a number`() {
        for (p in listOf("0", "65536", "-1", "abc", "", "22 ")) assertEquals("port '$p'", "Port must be 1–65535", err(port = p))
    }

    @Test fun `port bounds are inclusive`() {
        assertNull(err(port = "1"))
        assertNull(err(port = "65535"))
    }

    @Test fun `the first problem wins`() = assertEquals("Name is required", err(name = "", host = "", user = "", port = "x"))
}

class HelperVersionTest {
    private fun cmp(a: String, b: String) = compareVersions(a, b).coerceIn(-1, 1)

    @Test fun `dotted versions compare numerically`() {
        assertEquals(0, cmp("0.2.0", "0.2.0"))
        assertEquals(-1, cmp("0.1.0", "0.2.0"))
        assertEquals(1, cmp("0.10.0", "0.9.1"))
        assertEquals(1, cmp("1.0", "0.99.99"))
    }

    @Test fun `missing and non-numeric parts count as zero`() {
        assertEquals(0, cmp("0.2", "0.2.0"))
        assertEquals(0, cmp("0.2.0-dev", "0.2.0"))
        assertEquals(-1, cmp("", "0.2.0"))
    }

    @Test fun `outdated helpers get a note, current ones none`() {
        assertEquals("helper 0.1.0 is out of date; update it to $MIN_HELPER_VERSION (see docs)", Hello(version = "0.1.0").outdatedNote())
        assertEquals("helper ? is out of date; update it to $MIN_HELPER_VERSION (see docs)", Hello(version = "").outdatedNote())
        assertNull(Hello(version = MIN_HELPER_VERSION).outdatedNote())
        assertNull(Hello(version = "0.4.1").outdatedNote())
    }

    @Test fun `hello decodes ops, and defaults them for old helpers`() {
        assertEquals(listOf("ping", "type"), json.decodeFromString<Hello>("""{"version":"0.2.0","ops":["ping","type"]}""").ops)
        assertEquals(emptyList<String>(), json.decodeFromString<Hello>("""{"version":"0.1.0"}""").ops)
    }
}

class CopyTextTest {
    @Test fun `trailing newlines are dropped`() = assertEquals("ls -la", copyText("ls -la\n\n"))
    @Test fun `CRLF endings are dropped too`() = assertEquals("a\r\nb", copyText("a\r\nb\r\n"))
    @Test fun `inner newlines and leading space stay`() = assertEquals("  a\n\nb", copyText("  a\n\nb\n"))
    @Test fun `empty stays empty`() = assertEquals("", copyText("\n"))
}


class PickerPathTest {
    @Test fun `child of root`() = assertEquals("/etc", childPath("/", "etc"))
    @Test fun `child of a directory`() = assertEquals("/home/user/src", childPath("/home/user", "src"))
    @Test fun `start from the field`() = assertEquals("~/work", pickerStart(" ~/work "))
    @Test fun `empty field starts at home`() = assertEquals("~", pickerStart(""))
}

class HangingIndentTest {
    /** Each run as (its text, its hanging indent in em or null). */
    private fun runs(text: String) = indentRuns(AnnotatedString(text)).map { r ->
        r.text to r.paragraphStyles.singleOrNull()?.let { p ->
            assertEquals(0 to r.length, p.start to p.end)  // one paragraph over the whole run
            p.item.textIndent?.restLine?.value
        }
    }

    @Test fun `unindented lines stay one run with no paragraph style`() {
        assertEquals(listOf("abc\ndef" to null), runs("abc\ndef"))
    }

    @Test fun `lines with the same indent share a run and the newline between runs is left out`() {
        assertEquals(
            listOf("  two\n  more" to 2 * MONO_EM_PER_CHAR, "none" to null, "    four spaces here" to 4 * MONO_EM_PER_CHAR),
            runs("  two\n  more\nnone\n    four spaces here"),
        )
    }

    @Test fun `tabs count to the next tab stop and blank lines join their run`() {
        assertEquals(listOf("\tx y\n   \n" to 8 * MONO_EM_PER_CHAR), runs("\tx y\n   \n"))
        assertEquals(listOf("\n  a" to 2 * MONO_EM_PER_CHAR, "b\n" to null), runs("\n  a\nb\n"))
        assertEquals(listOf("" to null), runs(""))
    }

    @Test fun `the runs rejoined with newlines give back the text`() {
        val text = "  a\n    b\nc\n\n  d\n  e"
        assertEquals(text, indentRuns(AnnotatedString(text)).joinToString("\n") { it.text })
    }

    @Test fun `a hanging indent deeper than the cap is capped, a shallower one kept`() {
        val wide = " ".repeat(86) + "77526 tokens"
        val out = indentRuns(AnnotatedString("$wide\n  two"), maxIndent = 32)
        assertEquals(listOf(32 * MONO_EM_PER_CHAR, 2 * MONO_EM_PER_CHAR),
            out.map { it.paragraphStyles.single().item.textIndent?.restLine?.value })
        assertEquals(listOf(null), indentRuns(AnnotatedString("    x"), maxIndent = 0).map { r -> r.paragraphStyles.singleOrNull() })
    }

    @Test fun `the cap is half the view in columns, down to a tab stop`() {
        assertEquals(32, hangingCap(395f, 6f))   // 65 columns: half is 32
        assertEquals(24, hangingCap(395f, 7.5f))  // 52 columns: 26, down to 24
        assertEquals(6, hangingCap(80f, 6f))      // under 8: as is
        assertEquals(0, hangingCap(395f, 0f))     // not measured yet
    }

    @Test fun `existing spans are kept`() {
        val src = buildAnnotatedString { withStyle(SpanStyle(color = Color.Red)) { append("  red") } }
        val out = indentRuns(src).single()
        assertEquals(src.spanStyles, out.spanStyles)
        assertEquals("  red", out.text)
    }

    @Test fun dragSteps_accumulatesAndKeepsTheRemainder() {
        assertEquals(0 to 60f, dragSteps(0f, 60f, 100f))
        assertEquals(1 to 20f, dragSteps(60f, 60f, 100f))
        assertEquals(-2 to -10f, dragSteps(0f, -210f, 100f))
    }

    @Test fun dragSteps_directionChangeDropsPending() {
        assertEquals(0 to -30f, dragSteps(90f, -30f, 100f))
    }

    @Test fun inboxOrder_pinsFirstInPinOrderThenByActivity() {
        data class R(val k: String, val t: Long)
        val rows = listOf(R("nix|%1", 10), R("nix|%2", 50), R("core|%0", 30), R("nix|%3", 40))
        val out = inboxOrder(rows, { it.k }, { it.t }, listOf("nix|%3", "nix|%1"))
        assertEquals(listOf("nix|%3", "nix|%1", "nix|%2", "core|%0"), out.map { it.k })
    }

    @Test fun prunePins_dropsGonePanesOfThatServerOnly() {
        val pins = listOf("nix|%1", "nix|%9", "core|%9")
        assertEquals(listOf("nix|%1", "core|%9"), prunePins(pins, "nix", setOf("%1", "%2")))
    }

    @Test fun folderNameError_singleComponentOnly() {
        assertEquals(null, folderNameError("new project"))
        assertEquals("Type a name", folderNameError("  "))
        assertEquals("Not a usable name", folderNameError(".."))
        assertEquals("No / in a folder name", folderNameError("a/b"))
    }

    @Test fun unread_andSeenReconciling() {
        assertEquals(false, isUnread(100, null))
        assertEquals(false, isUnread(100, 100))
        assertEquals(true, isUnread(101, 100))
        val seen = mapOf("nix|%1" to 50L, "nix|%9" to 10L, "core|%1" to 5L)
        assertEquals(mapOf("nix|%1" to 50L, "core|%1" to 5L, "nix|%2" to 70L),
            reconcileSeen(seen, "nix", mapOf("%1" to 60L, "%2" to 70L)))
    }

    @Test fun modelLabel_shortensClaudeIds() {
        assertEquals("Opus 5.5", modelLabel("claude-opus-5-5"))
        assertEquals("Haiku 5.5", modelLabel("claude-haiku-5-5"))
        assertEquals("Sonnet 4", modelLabel("claude-sonnet-4-20250514"))
        assertEquals("fake-1", modelLabel("fake-1"))
        assertEquals("Opus 5.5 · high", modelLine("claude-opus-5-5", "high"))
        assertEquals("medium", modelLine(null, "medium"))
        assertEquals(null, modelLine(null, null))
    }

    @Test fun urlRanges_trimPunctuationAndUnmatchedBrackets() {
        val s = "see https://a.io/x. and (https://b.io/y_(z)) or https://c.io/q?a=1, done"
        assertEquals(listOf("https://a.io/x", "https://b.io/y_(z)", "https://c.io/q?a=1"), urlRanges(s).map { s.substring(it) })
        assertEquals(emptyList<IntRange>(), urlRanges("no links here"))
    }

    @Test fun keyRow_helpers() {
        val custom = listOf(KeyButton("c:1", "vim save", listOf("Escape", ":w", "Enter")))
        val known = keyCatalog(custom).keys
        assertEquals(listOf("s:ctrl", "c:1", "k:Escape"), cleanKeyRow(listOf("s:ctrl", "gone", "c:1", "s:ctrl", "k:Escape"), known))
        assertEquals(listOf("b", "a", "c"), moveItem(listOf("a", "b", "c"), 1, -1))
        assertEquals(listOf("b", "c", "a"), moveItem(listOf("a", "b", "c"), 0, 5))
        assertEquals(listOf("C-a", "d"), parseKeyNames("  C-a   d "))
        assertEquals("k:n", DEFAULT_KEY_ROW.last())
        assertTrue(DEFAULT_KEY_ROW.all { it in known })
    }

    @Test fun keyRow_newDefaultAndMigration() {
        // Same buttons as before, reordered: Esc first, nothing lost, nothing repeated.
        assertEquals("k:Escape", DEFAULT_KEY_ROW.first())
        assertEquals(KEY_ROW_V1.toSet(), DEFAULT_KEY_ROW.toSet())
        assertEquals(DEFAULT_KEY_ROW.size, DEFAULT_KEY_ROW.distinct().size)
        assertEquals(DEFAULT_KEY_ROW, migrateKeyRow(KEY_ROW_V1))  // never arranged: the new default
        val mine = KEY_ROW_V1 - "s:fn"
        assertEquals(mine, migrateKeyRow(mine))  // the user's own row stays
        assertEquals(DEFAULT_KEY_ROW, migrateKeyRow(DEFAULT_KEY_ROW))
        // the old default plus the user's own button at the end: still never arranged; the button stays
        assertEquals(DEFAULT_KEY_ROW + "c:1794792115542", migrateKeyRow(KEY_ROW_V1 + "c:1794792115542"))
    }

    @Test fun liveEdit_diffsAgainstTheFieldBefore() {
        val s = "        "
        assertEquals(0 to "x", liveEdit(s, s + "x"))
        assertEquals(1 to "", liveEdit(s, s.dropLast(1)))
        assertEquals(0 to "xy", liveEdit(s, s + "xy"))  // two keys in one edit
        assertEquals(0 to " ", liveEdit(s, "$s "))
        assertEquals(0 to "x", liveEdit(s, "    x    "))  // the cursor moved into the spaces
        assertEquals(8 to "pasted", liveEdit(s, "pasted"))  // the field's text replaced
    }

    @Test fun isPathSummary_pathToolsAndBarePaths() {
        assertTrue(isPathSummary("Read", "/home/u/project/src/main.kt"))
        assertTrue(isPathSummary("Edit", "a.kt, b.kt"))  // Codex's file changes map to Edit
        assertTrue(isPathSummary("write_to_file", "~/notes/todo.md"))
        assertFalse(isPathSummary("Bash", "cat /tmp/x"))
        assertFalse(isPathSummary("Grep", "TODO"))
        assertFalse(isPathSummary("Bash", null))
    }

    @Test fun dragReorder_swapsPastHalfANeighbour() {
        val w = { _: String -> 100 }
        assertEquals(listOf("a", "b", "c") to 40f, dragReorder(listOf("a", "b", "c"), "a", 40f, w))
        assertEquals(listOf("b", "a", "c") to -40f, dragReorder(listOf("a", "b", "c"), "a", 60f, w))
        assertEquals(listOf("b", "c", "a") to 50f, dragReorder(listOf("a", "b", "c"), "a", 250f, w))
        assertEquals(listOf("a", "c", "b") to 20f, dragReorder(listOf("a", "b", "c"), "c", -80f, w))
    }
}

class DragStepsGuardTest {
    @Test fun `a zero, negative or NaN step gives no steps and ends`() {
        assertEquals(0 to 0f, dragSteps(0f, 500f, 0f))
        assertEquals(0 to 0f, dragSteps(10f, 500f, -3f))
        assertEquals(0 to 0f, dragSteps(10f, 500f, Float.NaN))
    }

    @Test fun `a non-finite drag resets the pending distance`() {
        assertEquals(0 to 0f, dragSteps(0f, Float.NaN, 100f))
        assertEquals(0 to 0f, dragSteps(0f, Float.POSITIVE_INFINITY, 100f))
    }

    @Test fun `a huge step (unmeasured page) gives nothing and keeps the distance`() =
        assertEquals(0 to 120f, dragSteps(60f, 60f, Float.MAX_VALUE))
}

class PaneMarksTest {
    @Test fun `an empty pane list prunes no pins and no seen-times`() {
        val pins = listOf("nix|%1", "core|%2")
        assertEquals(pins, prunePins(pins, "nix", emptySet()))
        val seen = mapOf("nix|%1" to 5L, "core|%2" to 7L)
        assertEquals(seen, reconcileSeen(seen, "nix", emptyMap()))
    }

    @Test fun `rekeyServer moves a renamed server's keys and drops a deleted one's`() {
        assertEquals("box|%1", rekeyServer("nix|%1", "nix", "box"))
        assertEquals(null, rekeyServer("nix|%1", "nix", null))
        assertEquals("core|%1", rekeyServer("core|%1", "nix", null))
        // Only the whole name before the separator matches.
        assertEquals("nix2|%1", rekeyServer("nix2|%1", "nix", "box"))
    }

    @Test fun `a server name can't contain the pin separator`() =
        assertEquals("Name can't contain |", serverFormError("a|b", "h", "u", "22", emptySet()))
}

class UploadTest {
    private fun chunks(size: Int, chunk: Int): List<Pair<Int, String?>> {
        val out = mutableListOf<Pair<Int, String?>>()
        uploadChunks(ByteArray(size) { it.toByte() }.inputStream(), chunk) { b, part -> out += b.size to part }
        return out
    }

    @Test fun `what fits in one chunk goes single-shot`() {
        assertEquals(listOf(0 to null), chunks(0, 4))
        assertEquals(listOf(3 to null), chunks(3, 4))
        assertEquals(listOf(4 to null), chunks(4, 4))
    }

    @Test fun `larger input goes first, middle…, last`() {
        assertEquals(listOf(4 to "first", 1 to "last"), chunks(5, 4))
        assertEquals(listOf(4 to "first", 4 to "last"), chunks(8, 4))
        assertEquals(listOf(4 to "first", 4 to "middle", 4 to "middle", 2 to "last"), chunks(14, 4))
    }

    @Test fun `chunks carry the bytes in order`() {
        val src = ByteArray(1000) { (it * 7).toByte() }
        val out = java.io.ByteArrayOutputStream()
        // A stream that returns short reads: readUpTo must still fill each chunk.
        val trickle = object : java.io.FilterInputStream(src.inputStream()) {
            override fun read(b: ByteArray, off: Int, len: Int) = super.read(b, off, minOf(len, 7))
        }
        uploadChunks(trickle, 128) { b, _ -> out.write(b) }
        assertTrue(src.contentEquals(out.toByteArray()))
    }

    @Test fun `the capped stream fails past its cap and says so`() {
        val s = CappedInputStream(ByteArray(10).inputStream(), 8, "too big")
        val e = runCatching { s.readBytes() }.exceptionOrNull()
        assertEquals("too big", e?.message)
        assertTrue(s.exceeded)
        val ok = CappedInputStream(ByteArray(8).inputStream(), 8, "too big")
        assertEquals(8, ok.readBytes().size)
        assertFalse(ok.exceeded)
    }

    @Test fun `size limits are checked before reading`() {
        assertEquals("file too large (over 256 MB)", uploadRefusal(false, UPLOAD_FILE_MAX + 1))
        assertNull(uploadRefusal(false, UPLOAD_FILE_MAX))
        assertNull(uploadRefusal(true, UPLOAD_IMAGE_MAX))  // images are shrunk
        assertEquals("image too large (over 60 MB)", uploadRefusal(true, UPLOAD_IMAGE_MAX + 1))
        assertNull(uploadRefusal(false, null))  // unknown: the capped stream decides
    }

    @Test fun `chunked uploads from helper 0_3_0`() {
        assertFalse(chunkedUploads("0.2.0"))
        assertFalse(chunkedUploads(""))
        assertTrue(chunkedUploads("0.3.0"))
        assertTrue(chunkedUploads("0.10.1"))
    }

    @Test fun `tokens fit the helper's pattern`() {
        repeat(20) { assertTrue(Regex("[A-Za-z0-9]{8,32}").matches(uploadToken())) }
        assertEquals(uploadToken(java.util.Random(1)), uploadToken(java.util.Random(1)))
    }

    @Test fun `exif orientations turn upright`() {
        assertEquals(0 to false, exifTransform(1))
        assertEquals(0 to false, exifTransform(0))  // undefined
        assertEquals(90 to false, exifTransform(6))  // a phone held upright
        assertEquals(270 to false, exifTransform(8))
        assertEquals(180 to false, exifTransform(3))
        assertEquals(0 to true, exifTransform(2))
        assertEquals(90 to true, exifTransform(5))
    }
}

class WebUrlTest {
    @Test fun `only http and https are links`() {
        assertTrue(isWebUrl("https://example.com/a?b=1"))
        assertTrue(isWebUrl("HTTP://example.com"))
        assertFalse(isWebUrl("file:///sdcard/x"))
        assertFalse(isWebUrl("intent://scan#Intent;end"))
        assertFalse(isWebUrl("javascript:alert(1)"))
        assertFalse(isWebUrl("https://"))
        assertFalse(isWebUrl(""))
    }

    @Test fun `file links are paths and file URIs, with or without a line`() {
        for (t in listOf("STRONGER.md", "./audits/report.md", "../x/y.lean", "/home/u/a.txt", "~/n.log", "file:///a/b%20c.md",
                "FILE:/x", "notes.md:12", "src/a.py:12:5", "a.py#L3", "Makefile", "<My File.md>", " bundle.zip ",
                "vscode://file/home/u/a.py:12:5", "cursor://file/x.md", "audits/notes.txt#L3", "sandbox:/w/audits/pack.zip"))
            assertTrue(t, isFileLink(t))
        for (t in listOf("https://example.com/a.md", "http://x", "mailto:a@b.c", "intent://scan#Intent;end",
                "javascript:alert(1)", "#section", "", "  ", "vscode://settings/x"))
            assertFalse(t, isFileLink(t))
    }

    @Test fun `a visible input line means no menu`() {
        assertTrue(menuUp(true, "idle", ""))
        assertTrue(menuUp(false, "waiting", null))  // a dialog with no card
        assertFalse(menuUp(false, "waiting", ""))  // idle Claude flagged by its idle hook: Send stays on
        assertFalse(menuUp(false, "idle", null))
    }

    @Test fun `sizes read as bytes, KB or MB`() {
        assertEquals(listOf("980 bytes", "14 KB", "2.0 MB"), listOf(980L, 14_000L, 2_057_658L).map { sizeText(it) })
    }

    @Test fun `file references in code spans and bare file URIs become links`() {
        assertEquals("See [`docs/notes.md`](<docs/notes.md>) and [`src/a.py:12`](<src/a.py:12>).",
            linkFileRefs("See `docs/notes.md` and `src/a.py:12`."))
        assertEquals("[`STRONGER.md`](<STRONGER.md>), [`~/w/x`](<~/w/x>), [`/tmp/out/`](</tmp/out/>)",
            linkFileRefs("`STRONGER.md`, `~/w/x`, `/tmp/out/`"))
        assertEquals("`tdroid_agent.py` and [`agent/tdroid_agent.py`](<agent/tdroid_agent.py>)",
            linkFileRefs("`tdroid_agent.py` and `agent/tdroid_agent.py`"))  // a bare source name is a mention
        for (code in listOf("git status", "origin/main", "foo()", "v1.2", "x = 1", "e.g.", "a.b.c", "/", "--force"))
            assertEquals(code, "`$code`", linkFileRefs("`$code`"))
        assertEquals("log at [run 1.log](file:///w/p/run%201.log).", linkFileRefs("log at file:///w/p/run%201.log."))
        val kept = "[`a.md`](a.md) ![x](pic.png) [f](file:///a.md)\n```\n`b.md` file:///c.md\n```\n"
        assertEquals(kept, linkFileRefs(kept))
    }

    @Test fun `Codex directives - a visualization links its page, references go`() {
        val vis = "Try it.\n\uE200visualize\uE202{\"path\":\"/w/proj/work/loops.html\",\"mode\":\"wide\"}\uE201\nThe weights"
        assertEquals("Try it.\n\n\n[Visualization: loops.html](</w/proj/work/loops.html>)\n\n\nThe weights", codexDirectives(vis))
        assertEquals("As shown. Next", codexDirectives("As shown.\uE200cite\uE202turn0search3\uE201 Next"))
        assertEquals("x", codexDirectives("x\uE200genui\uE202{\"citation\":{\"a\":1}}\uE201"))
        assertEquals("plain \$5", codexDirectives("plain \$5"))
        assertTrue(isHtmlPath("/a/b.HTML")); assertFalse(isHtmlPath("/a/b.md"))
    }

    @Test fun `Codex citations become file links`() {
        assertEquals("see [src/a.py:12](<src/a.py#L12>) and [b c.md](<b c.md>).",
            codexCitations("see 【F:src/a.py†L12-L20】 and 【F:b c.md】."))
        assertEquals("plain 【x】 stays", codexCitations("plain 【x】 stays"))
    }

    @Test fun `underlined labels on a Codex screen link to their files`() {
        // As Codex 0.177 drew them (capture-pane -e): a link is its label, underlined, with no OSC 8 target.
        val screen = "\u001b[2m• \u001b[0;4m\u001b[38;5;111mFull audit report\u001b[0m and \u001b[4m\u001b[38;5;111mBundle\u001b[0m\n" +
            "  \u001b[38;5;116m•\u001b[39m \u001b[4m\u001b[38;5;111maudits/notes.txt:3\u001b[0m\n" +
            "  \u001b[4mjust emphasis\u001b[0m and \u001b[4m\u001b]8;;https://x.io\u001b\\x.io/a\u001b]8;;\u001b\\\u001b[0m"
        val labels = fileLinkLabels(listOf("- [Full audit report](audits/report.md)\n- [web](https://x.io) [Bundle](<my bundle.zip>)"))
        assertEquals(mapOf("Full audit report" to "audits/report.md", "Bundle" to "<my bundle.zip>"), labels)
        val a = linkUnderlined(Ansi.toAnnotated(screen, Color.White, Color.Black), labels)
        val links = a.getLinkAnnotations(0, a.length).sortedBy { it.start }.map {
            a.text.substring(it.start, it.end) to (it.item as androidx.compose.ui.text.LinkAnnotation.Url).url
        }
        assertEquals(listOf("Full audit report" to "audits/report.md", "Bundle" to "<my bundle.zip>",
            "audits/notes.txt:3" to "audits/notes.txt:3", "x.io/a" to "https://x.io"), links)
    }

    @Test fun agentMenuPerHarness() {
        val labels = listOf("Model & effort", "Rewind", "Resume")
        val claude = agentActions("claude")
        assertEquals(labels, claude.map { it.label })
        assertEquals(listOf("/model", "/rewind", "/resume").map { SendAction.Text(it) }, claude.map { it.send })
        assertTrue(claude.none { it.screen || it.idleOnly })  // each opens a menu with a card, busy or not
        // agy's /rewind restores the workspace files too, unasked (1.6.1): Esc Esc, its chat-only picker (a card)
        val agy = agentActions("agy")
        assertEquals(labels, agy.map { it.label })
        assertEquals(listOf(SendAction.Text("/model"), SendAction.Keys(listOf("Escape", "Escape")), SendAction.Text("/resume")),
            agy.map { it.send })
        assertEquals(listOf(false, true, false), agy.map { it.idleOnly })  // its first Esc would stop a turn
        assertTrue(agy.none { it.screen })
        // Claude queues /rewind while it works: say when the list will come
        assertEquals(listOf(null, "Claude will show the rewind list when this turn ends", null), agentActions("claude").map { it.busyNote })
        assertTrue(agentActions("agy").all { it.busyNote == null })
        val codex = agentActions("codex")
        assertEquals(labels, codex.map { it.label })
        assertEquals(SendAction.Text("/model"), codex[0].send)
        // no /rewind: Esc Esc (never ←, which opens Codex's agents list); its first Esc would stop a turn
        assertEquals(SendAction.Keys(listOf("Escape", "Escape")), codex[1].send)
        assertTrue(codex[1].screen && codex[1].idleOnly)
        assertEquals(AgentAction("Resume", SendAction.Text("/resume")), codex[2])  // its picker has a card (0.179)
        assertTrue(agentActions("pi").isEmpty() && agentActions("bash").isEmpty())
    }

    @Test fun inputLineAfterRewind() {
        val old = "Reply with only the word BRAVO and nothing else."
        // a menu up (the rewind's), then the input line holding your old message: an empty composer takes it
        var armed = inputArmed(false, promptUp = true, input = null)
        assertTrue(armed)
        armed = inputArmed(armed, promptUp = false, input = null)  // "Summarizing…": no input box yet
        assertTrue(armed)
        assertEquals(old, inputToAdopt("", live = false, input = old, armed = armed))
        assertFalse(inputArmed(armed, promptUp = false, input = old))  // once
        assertNull(inputToAdopt("", false, old, armed = false))  // typed there (or ↑ in Claude): left alone
        assertNull(inputToAdopt("my draft", false, old, armed = true))  // a draft is never overwritten
        assertNull(inputToAdopt("", live = true, input = old, armed = true))
        assertNull(inputToAdopt("", false, "", armed = true))
        // Send pastes after text it didn't take: said over the composer, not otherwise
        assertEquals("Claude's input line already holds “$old”: Send adds to it", inputNote("Claude", old, null, "ECHO", hidden = false))
        assertNull(inputNote("Claude", old, adopted = old, draft = "edited", hidden = true))  // taken: Send replaces it
        assertNull(inputNote("Claude", old, null, "", hidden = false))  // the screen view shows the line itself
        assertEquals("In Claude's input line, not sent: “$old” (tap to edit it here)", inputNote("Claude", old, null, "", hidden = true))
        assertEquals("In Claude's input line, not sent: “[Pasted text #1 +120 lines]” (too long to edit here: see Screen)",
            inputNote("Claude", "[Pasted text #1 +120 lines]", null, "", hidden = true, whole = false))
        assertNull(inputNote("Claude", "", null, "", hidden = true))
        assertNull(inputNote("Claude", "", null, "ECHO", hidden = true))
        assertNull(inputNote("Claude", null, null, "ECHO", hidden = true))
    }

    @Test fun `exit hint and Claude's scrolled-up marker`() {
        val box = "─".repeat(20) + "\n❯ \n" + "─".repeat(20) + "\n"
        assertTrue(exitHint("done\n$box  \u001b[2mctrl+c again to exit\u001b[0m\n\n"))
        for (t in listOf("Press Ctrl-C again to exit", "ctrl + c again to quit", "^C again to exit")) assertTrue(t, exitHint(box + t))
        // said in the conversation, not in the bottom rows
        assertFalse(exitHint("Claude says ctrl+c again to exit\n\nok\n$box  auto mode on\n  ? for shortcuts"))
        assertTrue(claudeScrolledUp("  text    1 new message \u001b[1m(ctrl+end)\u001b[0m ↓"))
        assertTrue(claudeScrolledUp("Jump to bottom (ctrl+end) ↓ ."))
        assertFalse(claudeScrolledUp("press ctrl+end to go down"))
    }

    @Test fun shiftAndToggles() {
        assertEquals("S-Up", modifiedKey("Up", false, false, shift = true))
        assertEquals("BTab", modifiedKey("Tab", false, false, shift = true))
        assertEquals("C-M-S-Up", modifiedKey("Up", true, true, shift = true))
        assertEquals(SendAction.Keys(listOf("C-j")), sendAction("", false, false, false, false, shift = true))
        assertEquals(SendAction.PasteThen("line one", listOf("C-j")), sendAction("line one", false, false, false, false, shift = true))
        assertEquals("C-j", modifiedKey("Enter", false, false, shift = true))  // tmux 3.4 types "S-Enter" as text
        assertEquals("C-M-S-Enter", modifiedKey("Enter", true, true, shift = true))
        assertTrue(isModifierSpec(listOf("C-M-")) && isModifierSpec(listOf("S-")) && !isModifierSpec(listOf("C-b")))
        val mods = KeyButton("c:1", "Hyper", listOf("C-M-"), latch = true)
        val prefix = KeyButton("c:2", "tmux", listOf("C-b"), latch = true)
        assertEquals(listOf("C-b", "C-M-x"), armedKeys("x", listOf(mods, prefix)))
        assertEquals(listOf("Enter"), armedKeys("Enter", emptyList()))
        assertTrue("s:shift" in DEFAULT_KEY_ROW)
    }

    @Test fun reconcileSeen_keepsOtherSessionsPanes() {
        val seen = mapOf("nix|%1" to 10L, "nix|%5" to 20L, "nix|%9" to 30L)
        // the list shows one session (%1); %5 lives in another session, %9 is gone from the server
        assertEquals(mapOf("nix|%1" to 10L, "nix|%5" to 20L),
            reconcileSeen(seen, "nix", mapOf("%1" to 15L), alive = setOf("%1", "%5")))
    }
}

class TableAndSnippetTest {
    @Test fun `columns are as wide as their widest cell, within bounds`() {
        // header "#", "Area", "Note"; a short row; a row with a long note
        assertEquals(listOf(3, 6, 36), tableColumnWidths(listOf(listOf(1, 4, 4), listOf(1, 6, 9), listOf(2, 5, 200)), 3, 36))
        assertEquals(listOf(3, 3), tableColumnWidths(listOf(listOf(1), listOf(0, 2)), 3, 36))  // a row with a missing cell
        assertEquals(emptyList<Int>(), tableColumnWidths(emptyList(), 3, 36))
    }

    @Test fun `search snippets drop markdown marks`() {
        assertEquals("…intro Field notes - Observation: the heron",
            plainMarkdown("…intro ## Field notes - **Observation**: the heron"))
        assertEquals("See notes.txt and run ls -la", plainMarkdown("See [notes.txt](file:///tmp/notes.txt) and run `ls -la`"))
        assertEquals("a_b 2*3 issue #5", plainMarkdown("a_b  2*3 issue #5"))
        assertEquals("Read back notes.txt…", plainMarkdown("Read back [notes.txt](file:///tmp/notes.txt…"))
    }

    @Test fun `search snippets show a table as its cells`() {
        assertEquals("Table: Mode · Cost · Procedural · 3 done",
            plainMarkdown("Table: | Mode | Cost | |------|:---:| | **Procedural** | 3 | done"))
        assertEquals("…dural Static · … more", plainMarkdown("…dural | Static | … | more"))
        assertEquals("…Static · Fixed…", plainMarkdown("…| Static | Fixed |…"))
        // pipes in code, or fewer than three, are not a table
        assertEquals("run ls | grep a | wc -l now", plainMarkdown("run `ls | grep a | wc -l` now"))
        assertEquals("cats | dogs", plainMarkdown("cats | dogs"))
        assertEquals("a · - · b", plainMarkdown("| a | - | b |"))  // a "-" cell isn't a separator
    }

    @Test fun snippetPickLeavesASpaceToTypeOn() {
        assertEquals("git status ", withSnippet("", "git status"))
        assertEquals("cd /tmp git log ", withSnippet("cd /tmp", "git log"))
        assertEquals("/compact ", withSnippet("  ", "/compact "))  // no double space
    }
}

class MathTest {
    private fun tex(s: String) = texToUnicode(s)

    @Test fun `the owner's agy examples read as agy shows them`() {
        assertEquals("tow₀(x) = x", tex("""\operatorname{tow}_0(x) = x"""))
        assertEquals("c ≤ K(ε) · rad(abc)^(1+ε).", tex("""c \;\le\; K(\varepsilon)\cdot \operatorname{rad}(abc)^{1+\varepsilon}."""))
        assertEquals("tow₆ → tow₅", tex("""\operatorname{tow}_6 \to \operatorname{tow}_5"""))
        assertEquals("log₂", tex("""\log_2"""))
        assertEquals("ε > 0", tex("""\varepsilon > 0"""))
    }

    @Test fun `nested powers convert innermost first`() {
        assertEquals("2^(2^(2ˣ))", tex("""2^{2^{2^x}}"""))
        assertEquals("e^(-x²)", tex("""e^{-x^2}"""))
    }

    @Test fun `superscripts and subscripts`() {
        assertEquals("x²", tex("x^2"))
        assertEquals("x₁₀", tex("x_{10}"))
        assertEquals("A⁻¹ Aᵀ ᵂ", tex("A^{-1} A^T ^W"))
        assertEquals("xᵢⱼ ₓ", tex("x_{ij} _x"))
        assertEquals("ⁿ⁺¹", tex("^{n + 1}"))  // TeX ignores spaces in a script
        assertEquals("x_q", tex("x_q"))  // no subscript q
        assertEquals("x_(i,j)", tex("x_{i,j}"))
        assertEquals("e^(iπ) x^π", tex("""e^{i\pi} x^\pi"""))
        assertEquals("90° f′(x)", tex("""90^\circ f^{\prime}(x)"""))
        assertEquals("∑ᵢ₌₁ⁿ i²", tex("""\sum_{i=1}^{n} i^2"""))
        assertEquals("∫₀¹ f(x) dx", tex("""\int_0^1 f(x)\,dx"""))
        assertEquals("lim_(n→∞) aₙ", tex("""\lim_{n \to \infty} a_n"""))
    }

    @Test fun `fractions roots and binomials`() {
        assertEquals("1/2 1/2", tex("""\frac{1}{2} \frac12"""))
        assertEquals("(n+1)/2", tex("""\dfrac{n+1}{2}"""))
        assertEquals("a/(2x) dy/dx x²/2 π/(2π)", tex("""\frac{a}{2x} \frac{dy}{dx} \tfrac{x^2}{2} \frac{\pi}{2\pi}"""))
        assertEquals("x = (-b ± √(b²-4ac))/(2a)", tex("""x = \frac{-b \pm \sqrt{b^2-4ac}}{2a}"""))
        assertEquals("√2 ³√x C(n, k)", tex("""\sqrt{2} \sqrt[3]{x} \binom{n}{k}"""))
    }

    @Test fun `greek letters fonts and names`() {
        assertEquals("ϵ ε ϕ φ ϑ Ω Δ", tex("""\epsilon \varepsilon \phi \varphi \vartheta \Omega \Delta"""))
        assertEquals("ℝⁿ 𝔽ₚ ℕ X", tex("""\mathbb{R}^n \mathbb{F}_p \mathbb N \mathbb{X}"""))
        assertEquals("O(n) v dx if", tex("""\mathcal{O}(n) \mathbf{v} \mathrm{d}x \text{if}"""))
        assertEquals("sin θ + max(a, b)", tex("""\sin\theta + \max(a, b)"""))
        assertEquals("a ≡ b (mod n)", tex("""a \equiv b \pmod{n}"""))
        assertEquals("x̂", tex("""\hat{x}"""))
        assertEquals("∀ x ∈ S, ∃ y: x ≠ y", tex("""\forall x\in S, \exists y: x \neq y"""))
    }

    @Test fun `spacing delimiters and layout`() {
        assertEquals("a  b|a    b|ab", tex("""a \quad b|a\qquad b|a\!b"""))
        assertEquals("(x) {x ∣ x > 0} ⟨u, v⟩", tex("""\left( x \right) \{ x \mid x > 0 \} \langle u, v \rangle"""))
        assertEquals("1 x > 0\n0 otherwise", tex("""\begin{cases} 1 & x > 0 \\ 0 & \text{otherwise} \end{cases}"""))
        assertEquals("df/dx |", tex("""\left. \frac{df}{dx} \right|"""))
    }

    @Test fun `unknown commands lose their backslash and stray braces go`() {
        assertEquals("foox", tex("""\foo{x}"""))
        assertEquals("ab", tex("{a}}b"))
        assertEquals("", tex("""\"""))
    }

    private fun md(s: String) = mathToUnicode(s)

    @Test fun `inline math in prose`() {
        assertEquals("Since tow₀(x) = x, done.", md($$$"""Since $\operatorname{tow}_0(x) = x$, done."""))
        assertEquals("then x² and y₁", md("""then \(x^2\) and \(y_1\)"""))
    }

    @Test fun `prices and shell variables stay`() {
        for (s in listOf($$$"It costs $5 and $10.", $$$"$HOME and $PATH", $$$"$5-$10", $$$"a $ b $ c", $$$"US$5 and US$6",
            $$$"$x$5", $$$"$a\n\nb$", $$$"""\$x\$""", $$$"$$ unclosed", "no math here"))
            assertEquals(s, md(s))
    }

    @Test fun `code is never touched`() {
        for (s in listOf($$$"```\n$x^2$\n```", $$$"~~~ sh\necho $$x$$\n~~~", $$$"```\n$x$", $$$"   ```\n   $a$b$\n   ```"))
            assertEquals(s, md(s))
        assertEquals($$$"`$x^2$` and x²", md($$$"`$x^2$` and $x^2$"))
        assertEquals($$$"``a ` $x$`` y", md($$$"``a ` $x$`` $y$"))
        assertEquals($$$"```\n$x$\n```\nx²", md($$$"```\n$x$\n```\n$x^2$"))
        // math never runs into a code span: the `$` there isn't a closing one
        for (s in listOf($$$"""$5 and $10, \$HOME, `$x^2$` in code""", $$$"$$10 `$$x$$`"))
            assertEquals(s, md(s))
    }

    @Test fun `display math gets a line of its own`() {
        assertEquals("so\nx²\nholds", md($$$"so $$x^2$$ holds"))
        assertEquals("a\nx²\nb", md($$$"a\n$$\nx^2\n$$\nb"))
        assertEquals("Then\n\nc ≤ K\n\nso", md("Then\n\n\\[\nc \\le K\n\\]\n\nso"))
        assertEquals("x.", md($$$"$$x$$."))
        assertEquals("- item\n  x²", md($$$"- item\n  $$x^2$$"))
        assertEquals("- x²\n> y₁", md($$$"- $$x^2$$\n> \\[y_1\\]"))  // a list or quote item keeps its math
    }

    @Test fun `markdown characters in math are escaped`() {
        assertEquals("""a\_q \* b""", md($$$"""$a_{q} * b$"""))
        assertEquals("""\[0, 1\] \|x\| a \< b""", md($$$"""$[0, 1]$ $|x|$ $a < b$"""))
        assertEquals("""\-x""", md($$$"""$$-x$$"""))
        assertEquals("\\> 0\nand x > 0", md($$$"""$$> 0$$ and $x > 0$"""))  // `>` only matters at a line's start
        assertEquals("""- \-x is negative""", md($$$"""- $-x$ is negative"""))  // not a nested list
    }

    @Test fun `escaped math renders literally in the chat's markdown`() {
        // The paragraph as MarkdownBubble's renderer draws it; unescaped, a^*b^* would turn italic.
        val s = md($$$"""Here $a_{q} * [b] |c| < d \sim e$ and $a^{*}b^{*}$ end.""")
        val para = MarkdownParser(GFMFlavourDescriptor()).buildMarkdownTreeFromString(s).children.single()
        val settings = DefaultAnnotatorSettings(TextLinkStyles(), SpanStyle(), markdownAnnotator(), highlightSpanStyle = SpanStyle())
        val shown = buildAnnotatedString { buildMarkdownAnnotatedString(s, para, settings) }
        assertEquals("Here a_q * [b] |c| < d ∼ e and a^*b^* end.", shown.text)
        assertTrue(shown.spanStyles.isEmpty())
    }
}

class MenuTapTest {
    private fun menu(id: String, vararg labels: String, sel: Int = 0) =
        Prompt("Run it?", options = labels.mapIndexed { i, l -> PromptOption("${i + 1}", l, selected = i == sel) }, id = id)

    @Test fun `a double tap answers one menu`() {
        val a = menu("a", "Yes", "No")
        val b = menu("b", "Yes", "No")
        assertTrue(tapCounts(null, a, 1_000_000))
        assertFalse(tapCounts(a, a, 1000))  // slow link: the answered menu still shows
        assertFalse(tapCounts(a, menu("a", "Yes", "No", sel = 1), 1000))  // only its highlight moved
        assertFalse(tapCounts(a, b, 200))  // the next menu came up under the finger
        assertFalse(tapCounts(null, b, 200))
        assertTrue(tapCounts(a, b, 500))
        assertTrue(tapCounts(null, a, 500))  // the pick failed
        assertTrue(tapCounts(a, a, 3000))  // never dead for good
    }

    @Test fun `in a picker a moved highlight is a change`() {
        val p = menu("m", "Opus", "Sonnet").copy(apply = listOf(PromptOption("s", "This session only", keys = listOf("s"))))
        assertFalse(tapCounts(p, p, 1000))
        assertTrue(tapCounts(p, p.copy(options = p.options.map { it.copy(selected = !it.selected) }), 500))
    }

    @Test fun `effort and highlight steps repeat, answers don't`() {
        assertTrue(isStep(PromptOption("→", "More effort", keys = listOf("Right"))))
        assertTrue(isStep(PromptOption("h", "Earlier message", keys = listOf("h"))))
        for (o in listOf(PromptOption("1", "Yes"), PromptOption("", "x", keys = listOf("Down", "Enter")), PromptOption("Esc", "Close", keys = listOf("Escape"))))
            assertFalse(o.label, isStep(o))
    }

    @Test fun `send names the menu shown, unless an older helper gave it no id`() {
        assertEquals("", shownPromptId(null))
        assertEquals("a", shownPromptId(menu("a", "Yes")))
        assertNull(shownPromptId(menu("", "Yes")))
    }

    @Test fun `one-row card labels never repeat a number`() {
        fun labels(vararg o: PromptOption) = o.indices.map { shortLabel(o.toList(), it) }
        assertEquals(listOf("9", "10", "11"), labels(PromptOption("9", "a"), PromptOption("10", "b"), PromptOption("11", "c")))
        assertEquals(listOf("1", "2", "Esc"), labels(PromptOption("", "a"), PromptOption("", "b"), PromptOption("Esc", "Close")))
        assertEquals(listOf("Other", "1", "2"), labels(PromptOption("", "Other"), PromptOption("1", "a"), PromptOption("2", "b")))
    }
}

class HostileTextTest {
    private fun convert(s: String) = mathToUnicode(linkFileRefs(codexCitations(codexDirectives(s))))

    @Test fun `a stray percent sign keeps the name as written`() {
        assertEquals("at [100%.md](file:///tmp/100%.md)", linkFileRefs("at file:///tmp/100%.md"))
        assertEquals("[%s](file://%s)", linkFileRefs("file://%s"))
    }

    // Each took from seconds to over a minute at this size (and the last three overflowed the stack).
    @Test(timeout = 20_000) fun `long repetitive text converts in linear time`() {
        for (u in listOf("[", "[1,", "[a](", "[a](<", "[a](< ", "\\(", "\\[", "\$x\$ ", "【F:", "\uE200a\uE202")) {
            val s = "`a` file:///x.md " + u.repeat(100_000 / u.length)
            convert(s)
            fileLinkLabels(listOf(s))
        }
        urlRanges("https://x.io/" + ")".repeat(100_000))
        convert("`" + "/a".repeat(9000) + "`")
        convert(">".repeat(19_000) + "\$x\$")
        convert("\uE200visualize\uE202{\"path\":\"" + "a".repeat(50_000) + "\"}\uE201")
    }

    @Test fun `a formula after an unclosed one still converts`() {
        assertEquals("\\(a `c` x² \\(b\n\nx²", mathToUnicode("\\(a `c` \\(x^2\\) \\(b\n\n\\(x^2\\)"))
    }

    @Test fun `links inside brackets are still kept`() {
        val kept = "[see [`a/b.md`](x.md) and [![`c/d.png`](e.png)](f.md)"
        assertEquals(kept, linkFileRefs(kept))
    }

    @Test fun `display math after a long line starts a new one`() =
        assertEquals("a".repeat(300) + "\nx²", mathToUnicode("a".repeat(300) + " $\$x^2$$"))
}
