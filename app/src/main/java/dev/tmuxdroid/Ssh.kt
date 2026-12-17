package dev.tmuxdroid

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import com.hierynomus.sshj.userauth.keyprovider.OpenSSHKeyV1KeyFile
import net.schmizz.sshj.common.Buffer
import net.schmizz.sshj.transport.verification.HostKeyVerifier
import net.schmizz.sshj.userauth.keyprovider.KeyProvider
import org.bouncycastle.crypto.generators.Ed25519KeyPairGenerator
import org.bouncycastle.crypto.params.Ed25519KeyGenerationParameters
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters
import org.bouncycastle.crypto.util.OpenSSHPrivateKeyUtil
import org.bouncycastle.crypto.util.OpenSSHPublicKeyUtil
import org.bouncycastle.jce.provider.BouncyCastleProvider
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PublicKey
import java.security.SecureRandom
import java.security.Security
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Android ships a stripped "BC" provider; sshj needs the full one. */
fun installBouncyCastle() {
    Security.removeProvider("BC")
    Security.insertProviderAt(BouncyCastleProvider(), 1)
}

/**
 * AES-GCM with a key that lives in the Android Keystore and never leaves this device. Encrypts the
 * SSH private key and [SecureStore] files. Blob layout: [iv length][iv][ciphertext+tag].
 */
object Vault {
    private const val ALIAS = "tdroid-key-wrap"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val kg = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        kg.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return kg.generateKey()
    }

    fun encrypt(plain: ByteArray): ByteArray {
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.ENCRYPT_MODE, key())
        val iv = c.iv
        return byteArrayOf(iv.size.toByte()) + iv + c.doFinal(plain)
    }

    fun decrypt(blob: ByteArray): ByteArray {
        val ivLen = blob[0].toInt()
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, blob, 1, ivLen))
        return c.doFinal(blob, 1 + ivLen, blob.size - 1 - ivLen)
    }
}

/** Small text files in the app's private storage, encrypted with [Vault]. */
class SecureStore(context: Context) {
    private val dir = context.filesDir
    private val _unreadable = MutableStateFlow<List<String>>(emptyList())
    /** Names of files that couldn't be decrypted this run (shown on the Servers screen). */
    val unreadable: StateFlow<List<String>> = _unreadable

    /**
     * The file's text, or null when it doesn't exist. A file that can't be decrypted (damaged, or its
     * Keystore key is gone) counts as absent: it is moved aside to `<name>.enc.bad` and reported in
     * [unreadable], so the app starts instead of crashing on every launch.
     */
    fun read(name: String): String? {
        val f = File(dir, "$name.enc")
        if (!f.exists()) return null
        return try {
            String(Vault.decrypt(f.readBytes()), Charsets.UTF_8)
        } catch (e: Exception) {
            f.renameTo(File(dir, "$name.enc.bad"))
            _unreadable.update { it + name }
            null
        }
    }

    /** Writes a temp file, syncs it to disk, then renames it over the old one (atomic on Linux). */
    @Synchronized
    fun write(name: String, text: String) {
        val tmp = File(dir, "$name.enc.tmp")
        FileOutputStream(tmp).use { out ->
            out.write(Vault.encrypt(text.toByteArray(Charsets.UTF_8)))
            out.fd.sync()
        }
        if (!tmp.renameTo(File(dir, "$name.enc"))) throw IOException("can't replace $name.enc")
    }
}

/**
 * The app's single ed25519 identity. The OpenSSH private key text is stored in filesDir,
 * encrypted with [Vault].
 */
class KeyManager(context: Context) {
    private val privFile = File(context.filesDir, "id_ed25519.enc")
    private val pubFile = File(context.filesDir, "id_ed25519.pub")

    @Synchronized
    fun publicKey(): String {
        if (!privFile.exists() || !pubFile.exists()) generate()
        return pubFile.readText().trim()
    }

    fun keyProvider(): KeyProvider {
        val pub = publicKey()
        val pem = String(Vault.decrypt(privFile.readBytes()), Charsets.UTF_8)
        return OpenSSHKeyV1KeyFile().apply { init(pem, pub) }
    }

    private fun generate() {
        val gen = Ed25519KeyPairGenerator()
        gen.init(Ed25519KeyGenerationParameters(SecureRandom()))
        val kp = gen.generateKeyPair()
        val priv = kp.private as Ed25519PrivateKeyParameters
        val pub = kp.public as Ed25519PublicKeyParameters
        val body = Base64.getMimeEncoder(70, "\n".toByteArray())
            .encodeToString(OpenSSHPrivateKeyUtil.encodePrivateKey(priv))
        val pem = "-----BEGIN OPENSSH PRIVATE KEY-----\n$body\n-----END OPENSSH PRIVATE KEY-----\n"
        val line = "ssh-ed25519 " +
            Base64.getEncoder().encodeToString(OpenSSHPublicKeyUtil.encodePublicKey(pub)) +
            " tmux-droid"
        privFile.writeBytes(Vault.encrypt(pem.toByteArray(Charsets.UTF_8)))
        pubFile.writeText(line + "\n")
    }
}

class HostKeyMismatch(host: String, expected: String, got: String) :
    Exception("Host key for $host changed: pinned $expected, got $got")

/**
 * Trust on first use: the first fingerprint seen for host:port is pinned; a different one is refused.
 * Pins are kept in [SecureStore] ("hostkeys"), since host:port names the user's servers.
 */
class HostKeyStore(context: Context, private val store: SecureStore) {
    private val pins: MutableMap<String, String> = load(context)

    private fun load(context: Context): MutableMap<String, String> {
        store.read("hostkeys")?.let { raw ->
            return runCatching { json.decodeFromString<Map<String, String>>(raw).toMutableMap() }.getOrDefault(mutableMapOf())
        }
        // Versions before 0.2 kept pins in plain SharedPreferences: move them over.
        val old = context.getSharedPreferences("hostkeys", Context.MODE_PRIVATE)
        val map = old.all.mapNotNull { (k, v) -> (v as? String)?.let { k to it } }.toMap().toMutableMap()
        store.write("hostkeys", json.encodeToString(map as Map<String, String>))
        old.edit().clear().apply()
        return map
    }

    private fun save() = store.write("hostkeys", json.encodeToString(pins.toMap()))

    @Synchronized fun pinned(host: String, port: Int): String? = pins["$host:$port"]
    @Synchronized fun forget(host: String, port: Int) { pins.remove("$host:$port"); save() }
    @Synchronized private fun pin(key: String, fp: String) { pins[key] = fp; save() }

    fun verifier(): HostKeyVerifier = object : HostKeyVerifier {
        override fun verify(hostname: String, port: Int, key: PublicKey): Boolean {
            val fp = fingerprint(key)
            val old = pinned(hostname, port)
            if (old == null) {
                pin("$hostname:$port", fp)
                return true
            }
            if (old != fp) throw HostKeyMismatch("$hostname:$port", old, fp)
            return true
        }

        override fun findExistingAlgorithms(hostname: String, port: Int): List<String> = emptyList()
    }

    companion object {
        /** Same format as `ssh-keygen -lf`: SHA256:<base64, no padding>. */
        fun fingerprint(key: PublicKey): String {
            val blob = Buffer.PlainBuffer().putPublicKey(key).compactData
            val digest = MessageDigest.getInstance("SHA-256").digest(blob)
            return "SHA256:" + Base64.getEncoder().withoutPadding().encodeToString(digest)
        }
    }
}
