package dev.tmuxdroid

import kotlinx.serialization.builtins.ListSerializer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Decoding with the app's own [json] instance, as the wire and the stored server list use it. */
class ModelsJsonTest {
    private inline fun <reified T> decode(s: String): T = json.decodeFromString(s)

    // ---- ServerConfig ----

    @Test fun `server config defaults and unknown keys`() {
        val c = decode<ServerConfig>("""{"name":"alpha","host":"example-host","user":"user","future":1}""")
        assertEquals(ServerConfig("alpha", "example-host", 22, "user", enabled = true), c)
    }

    @Test fun `server list round-trips`() {
        val list = listOf(ServerConfig("a", "example-host", 2222, "user"), ServerConfig("b", "example-host", 22, "user", enabled = false))
        val s = ListSerializer(ServerConfig.serializer())
        assertEquals(list, json.decodeFromString(s, json.encodeToString(s, list)))
    }

    // ---- Pane ----

    @Test fun `pane with only an id gets defaults`() {
        val p = decode<Pane>("""{"id":"%1","unknownField":[1,2]}""")
        assertFalse(p.live)
        assertNull(p.claude)
        assertEquals(0L, p.activity)
        assertEquals("", p.displayName)
    }

    @Test fun `displayName prefers the Claude session name`() {
        val p = decode<Pane>("""{"id":"%1","windowName":"win","cmd":"claude","claude":{"name":"fix the build"}}""")
        assertEquals("fix the build", p.displayName)
    }

    @Test fun `displayName falls back to the window name when the session name is blank`() {
        val p = decode<Pane>("""{"id":"%1","windowName":"win","cmd":"claude","claude":{"name":"  "}}""")
        assertEquals("win", p.displayName)
    }

    @Test fun `an agent without a session name is named by its agent, not a generic window name`() {
        val agy = decode<Pane>("""{"id":"%1","windowName":"bash","cmd":"antigravity","claude":{"harness":"agy"}}""")
        assertEquals("Antigravity", agy.displayName)
        val named = decode<Pane>("""{"id":"%1","windowName":"evo","cmd":"antigravity","claude":{"harness":"agy"}}""")
        assertEquals("evo", named.displayName)
        val shell = decode<Pane>("""{"id":"%1","windowName":"bash","cmd":"bash","claude":null}""")
        assertEquals("bash", shell.displayName)
    }

    @Test fun `displayName falls back to the command last`() {
        val p = decode<Pane>("""{"id":"%1","windowName":"","cmd":"htop","claude":null}""")
        assertEquals("htop", p.displayName)
    }

    @Test fun `claude info defaults`() {
        val c = decode<Pane>("""{"id":"%1","claude":{}}""").claude!!
        assertEquals("unknown", c.state)
        assertEquals("claude", c.harness)
        assertFalse(c.transcript)
        assertEquals("✦ ", c.glyph)
        assertEquals("Claude", c.agentName)
    }

    @Test fun `harness picks glyph and agent name`() {
        val pi = decode<ClaudeInfo>("""{"harness":"pi"}""")
        assertTrue(pi.isPi)
        assertEquals("π ", pi.glyph)
        assertEquals("pi", pi.agentName)
        val codex = decode<ClaudeInfo>("""{"harness":"codex"}""")
        assertEquals("◆ ", codex.glyph)
        assertEquals("Codex", codex.agentName)
    }

    // ---- Screen ----

    @Test fun `screen event defaults and ignored keys`() {
        val s = decode<Screen>("""{"ev":"screen","pane":"%1","text":"hi","more":true}""")
        assertEquals("%1", s.pane)
        assertEquals("hi", s.text)
        assertNull(s.status)
        assertNull(s.live)
        assertNull(s.prompt)
        assertNull(s.history)
        assertNull(s.historyAppend)
        assertFalse(s.alt)
        assertFalse(s.historyReset)
        assertEquals(Cursor(0, 0), s.cursor)
    }

    @Test fun `screen with a prompt, status and scrollback`() {
        val s = decode<Screen>(
            """{"pane":"%2","cursor":{"x":3,"y":4},"status":"Working","history":"a\nb\n","historyReset":true,
               "prompt":{"question":"Pick","options":[{"key":"1","label":"Yes","selected":true},
                                                       {"key":"","label":"medium","keys":["Down","Enter"]}]}}""")
        assertEquals(Cursor(3, 4), s.cursor)
        assertEquals("Working", s.status)
        assertTrue(s.historyReset)
        assertEquals(listOf("a", "b"), scrollbackReset(s.history, 1).lines)
        val opts = s.prompt!!.options
        assertEquals(listOf(listOf("1"), listOf("Down", "Enter")), opts.map { promptKeys(it) })
        assertTrue(opts[0].selected)
        assertEquals("", s.prompt!!.detail)
    }

    @Test fun `screen with a null prompt`() = assertNull(decode<Screen>("""{"pane":"%1","prompt":null}""").prompt)

    @Test fun `screen input line`() {
        assertNull(decode<Screen>("""{"pane":"%1"}""").input)  // older helpers: unknown
        assertEquals("", decode<Screen>("""{"pane":"%1","input":""}""").input)
        assertEquals("two\nlines", decode<Screen>("""{"pane":"%1","input":"two\nlines"}""").input)
    }

    // ---- Msg / Hello ----

    @Test fun `message with a tool call`() {
        val m = decode<Msg>("""{"uuid":"u1","role":"assistant","kind":"tool","tool":{"name":"Bash","input":"ls"},"extra":0}""")
        assertEquals("Bash", m.tool!!.name)
        assertEquals("ls", m.tool!!.input)
        assertFalse(m.tool!!.error)
        assertFalse(m.sidechain)
        assertNull(m.text)
    }

    @Test fun `hello ignores the ev key`() {
        val h = decode<Hello>("""{"ev":"hello","agent":"tdroid-agent","version":"0.2.0","proto":1,"host":"example-host"}""")
        assertEquals(Hello("tdroid-agent", "0.2.0", 1, "example-host", ""), h)
    }

    // ---- DirListing (list-dirs reply) ----

    @Test fun `list-dirs reply decodes, ok key ignored`() {
        val d = decode<DirListing>("""{"ok":true,"path":"/home/user/workspace","parent":"/home/user","dirs":["alpha","beta"],"truncated":false}""")
        assertEquals(DirListing("/home/user/workspace", "/home/user", listOf("alpha", "beta"), false), d)
    }

    @Test fun `list-dirs reply defaults`() {
        val d = decode<DirListing>("""{"ok":true,"path":"/","parent":"/"}""")
        assertEquals(emptyList<String>(), d.dirs)
        assertFalse(d.truncated)
        assertTrue(d.atRoot)
    }

    // ---- tolerant decoding ----

    @Test fun `a null for a defaulted field takes the default`() {
        val p = decode<Pane>("""{"id":"%1","live":null,"activity":null,"windowName":null}""")
        assertFalse(p.live)
        assertEquals(0L, p.activity)
        assertEquals("", p.windowName)
    }

    @Test fun `decodeList skips malformed elements`() {
        val el = json.parseToJsonElement("""[{"id":"%1"},{"session":"no id"},42,{"id":"%2","window":"x"},{"id":"%3"}]""")
        assertEquals(listOf("%1", "%3"), decodeList(Pane.serializer(), el).map { it.id })
    }

    @Test fun `decodeList of a missing or non-array value is empty`() {
        assertEquals(emptyList<Pane>(), decodeList(Pane.serializer(), null))
        assertEquals(emptyList<Pane>(), decodeList(Pane.serializer(), json.parseToJsonElement("""{"id":"%1"}""")))
    }
}
