package dev.tmuxdroid

import com.hierynomus.sshj.userauth.keyprovider.OpenSSHKeyV1KeyFile
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import net.schmizz.sshj.transport.verification.HostKeyVerifier
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.KeyPairGenerator
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

/**
 * [AgentConnection] against a private sshd on 127.0.0.1 (throwaway keys, high port). ForceCommand runs a
 * fake helper whatever the app asks for, so the user's own helper and tmux are never touched.
 * Skipped where there is no sshd or python3.
 */
class ConnectionTest {
    @get:Rule val tmp = TemporaryFolder()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private lateinit var sshd: Process
    private lateinit var proxy: Proxy
    private lateinit var conn: AgentConnection
    /** What the fake helpers read, one JSON line each. */
    private val log get() = File(tmp.root, "log")
    private val failed = CopyOnWriteArrayList<String>()

    /** Forwards to the sshd; while [frozen], links made before stay open but carry nothing, as after an outage. */
    private class Proxy(private val target: Int) {
        @Volatile var generation = 0
        @Volatile var down = false
        private val server = ServerSocket().apply {
            receiveBufferSize = 32 * 1024
            bind(InetSocketAddress(InetAddress.getLoopbackAddress(), 0))
        }
        val port get() = server.localPort
        fun freeze() { generation++ }
        init {
            thread(isDaemon = true) {
                while (true) {
                    val s = runCatching { server.accept() }.getOrNull() ?: break
                    if (down) { s.close(); continue }
                    val mine = generation
                    val u = Socket(InetAddress.getLoopbackAddress(), target)
                    for ((from, to) in listOf(s to u, u to s)) thread(isDaemon = true) {
                        runCatching {
                            val b = ByteArray(8192)
                            while (true) {
                                val n = from.getInputStream().read(b)
                                if (n < 0) break
                                while (generation != mine) Thread.sleep(50)
                                to.getOutputStream().write(b, 0, n)
                            }
                        }
                        runCatching { s.close() }; runCatching { u.close() }
                    }
                }
            }
        }
        fun close() = server.close()
    }

    @Before fun up() {
        val bin = File("/usr/sbin/sshd")
        val python = File("/usr/bin/python3")
        assumeTrue(bin.canExecute() && python.canExecute())
        installBouncyCastle()
        val dir = tmp.root
        for (k in listOf("host", "user")) {
            ProcessBuilder("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "$dir/$k").inheritIO().start().waitFor()
        }
        File(dir, "helper.py").writeText("""
import json, sys
def out(o): print(json.dumps(o), flush=True)
out({"ev": "hello", "version": "9.0.0", "ops": ["ping", "send", "pick"]})
for line in sys.stdin:
    with open("$dir/log", "a") as f: f.write(line)
    r = json.loads(line)
    t = r.get("text")
    if t == "refuse": out({"id": r["id"], "ok": False, "error": "menu changed: another one is up"})
    elif t == "die": sys.exit(0)
    else: out({"id": r["id"], "ok": True})
""")
        val port = ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { it.localPort }
        File(dir, "sshd.conf").writeText("""
Port $port
ListenAddress 127.0.0.1
HostKey $dir/host
AuthorizedKeysFile $dir/user.pub
StrictModes no
PidFile none
UsePAM no
PasswordAuthentication no
ForceCommand /usr/bin/python3 $dir/helper.py
""")
        sshd = ProcessBuilder(bin.path, "-D", "-f", "$dir/sshd.conf", "-E", "$dir/sshd.log").start()
        until("sshd") { runCatching { Socket(InetAddress.getLoopbackAddress(), port).close() }.isSuccess }
        proxy = Proxy(port)
        conn = connection(proxy.port)
    }

    @After fun down() {
        if (::conn.isInitialized) conn.stop()
        if (::proxy.isInitialized) proxy.close()
        if (::sshd.isInitialized) sshd.destroy()
        scope.cancel()
    }

    private fun connection(port: Int, pins: HostKeyVerifier = HostKeyStore(mutableMapOf()) { }.verifier()) = AgentConnection(
        ServerConfig("s", "127.0.0.1", port, System.getProperty("user.name")),
        { OpenSSHKeyV1KeyFile().apply { init(File(tmp.root, "user")) } }, pins, scope, now = { System.nanoTime() / 1_000_000 })

    private fun until(what: String, ms: Long = 10_000, f: () -> Boolean) {
        val end = System.nanoTime() + ms * 1_000_000
        while (!f()) {
            assertTrue("no $what in $ms ms", System.nanoTime() < end)
            Thread.sleep(20)
        }
    }

    /** Loopback's own send buffer would swallow a whole chunk: with a phone's, the write blocks in the socket. */
    private fun smallSendBuffer() {
        fun get(o: Any, f: String) = o.javaClass.getDeclaredField(f).apply { isAccessible = true }.get(o)!!
        (get(get(conn, "link"), "client") as net.schmizz.sshj.SSHClient).socket.sendBufferSize = 32 * 1024
    }

    private fun connected() = conn.status.value is ConnStatus.Connected
    private fun send(text: String) = conn.input("send", args("text" to text)) { failed += "$text: $it" }
    private fun received(text: String) = if (log.exists()) log.readLines().count { "\"text\":\"$text\"" in it } else 0

    @Test fun `a refused send is reported, others arrive in order`() {
        conn.start()
        until("hello") { connected() }
        val texts = (1..200).map { "t$it" }
        texts.forEach(::send)
        send("refuse")
        until("refusal") { failed.isNotEmpty() }
        assertEquals(listOf("refuse: menu changed: another one is up"), failed)
        assertEquals(texts + "refuse", log.readLines().map { it.substringAfter("\"text\":\"").substringBefore('"') })
        assertTrue("keepalive thread", Thread.getAllStackTraces().keys.any { it.name.startsWith("sshj-KeepAliveRunner") })
    }

    @Test fun `a send without a reply when the link drops may not have arrived, and is not sent again`() {
        conn.start()
        until("hello") { connected() }
        send("die")
        until("report") { failed.isNotEmpty() }
        assertEquals(listOf("die: $MAY_NOT_HAVE_ARRIVED"), failed)
        until("reconnect") { connected() }
        send("after")
        until("next send") { received("after") == 1 }
        assertEquals(1, received("die"))
    }

    @Test fun `offline a send waits, keys and unqueued sends don't`() {
        send("queued")
        conn.input("send", args("text" to "unqueued"), queue = false) { failed += "unqueued: $it" }
        conn.input("pick", args("text" to "pick")) { failed += "pick: $it" }
        assertEquals(listOf("unqueued: $NOT_SENT"), failed)
        assertEquals(1, conn.queued.value)
        conn.start()
        until("queued send") { received("queued") == 1 }
        assertEquals(1, log.readLines().size)
        assertEquals(0, conn.queued.value)
    }

    @Test fun `a link that died during an upload blocks nothing, and coming back replaces it`() = deadUpload(700_000)

    @Test fun `also when the upload waits for the channel's window`() = deadUpload(16_000_000)

    private fun deadUpload(size: Int) {
        conn.start()
        until("hello") { connected() }
        smallSendBuffer()
        proxy.freeze()
        val upload = scope.async { runCatching { conn.request("upload", args("data" to "x".repeat(size)), timeoutMs = 60_000) } }
        Thread.sleep(1_000)
        val t = System.nanoTime()
        send("lost")
        conn.wake()
        assertTrue("input waited for the socket", System.nanoTime() - t < 500_000_000)
        until("report", 5_000) { failed.isNotEmpty() }
        assertEquals(listOf("lost: $MAY_NOT_HAVE_ARRIVED"), failed)
        assertTrue(runBlocking { upload.await() }.exceptionOrNull() is NotConnected)
        until("reconnect", 2_000) { connected() }
    }

    @Test fun `stop returns at once on a dead link`() {
        conn.start()
        until("hello") { connected() }
        proxy.freeze()
        scope.async { runCatching { conn.request("upload", args("data" to "x".repeat(16_000_000))) } }
        Thread.sleep(1_000)
        send("lost")
        val t = System.nanoTime()
        conn.stop()
        conn.start()
        assertTrue("stop blocked", System.nanoTime() - t < 500_000_000)
        until("reconnect", 3_000) { connected() }
        until("report") { failed.isNotEmpty() }
    }

    @Test fun `coming back ends the wait between retries`() {
        proxy.down = true
        conn.start()
        Thread.sleep(3_500)  // past the 1 s and 2 s waits: the next is 4 s
        until("failure") { conn.status.value is ConnStatus.Failed }
        proxy.down = false
        conn.wake()
        until("reconnect", 1_500) { connected() }
    }

    // ---- host-key pins ----

    private val key = KeyPairGenerator.getInstance("RSA").apply { initialize(1024) }.generateKeyPair().public

    @Test fun `lost pins refuse the known servers until their key is forgotten`() {
        for (raw in listOf(null, "", "{broken")) {
            val saved = mutableListOf<String>()
            val store = HostKeyStore(HostKeyStore.parse(raw)) { saved += it }
            assertThrows(HostKeyMismatch::class.java) { store.verifier().verify("a", 22, key) }
            store.lostFor(listOf(ServerConfig("a", "a", 22, "u"), ServerConfig("b", "b", 22, "u")))
            val restarted = HostKeyStore(HostKeyStore.parse(saved.last())) { }
            restarted.lostFor(listOf(ServerConfig("c", "c", 22, "u")))
            for (s in listOf(store, restarted)) {
                assertThrows(HostKeyMismatch::class.java) { s.verifier().verify("a", 22, key) }
                assertTrue(s.verifier().verify("c", 22, key))  // a server added later: first connection
                s.forget("a", 22)
                assertTrue(s.verifier().verify("a", 22, key))
                assertEquals(HostKeyStore.fingerprint(key), s.pinned("a", 22))
                assertThrows(HostKeyMismatch::class.java) { s.verifier().verify("b", 22, key) }
            }
        }
    }

    @Test fun `lost pins stop the connection until the user confirms`() {
        val store = HostKeyStore(HostKeyStore.parse(null)) { }
        conn = connection(proxy.port, store.verifier())
        conn.start()
        until("refusal") { (conn.status.value as? ConnStatus.Failed)?.retrying == false }
        store.forget("127.0.0.1", proxy.port)
        store.lostFor(emptyList())
        conn.stop(); conn.start()
        until("hello") { connected() }
    }

    @Test fun `input errors read as sentences`() {
        assertEquals("Message not sent: the menu on screen changed first. Check it and try again", inputError("Message", "menu changed: x"))
        assertEquals("Input: $NOT_SENT", inputError("Input", NOT_SENT))
        assertEquals("""{"pane":"%1","text":"hi"}""", args("pane" to "%1", "text" to "hi", "prompt" to null).toString())
        assertEquals("""{"prompt":""}""", args("prompt" to "").toString())
    }
}
