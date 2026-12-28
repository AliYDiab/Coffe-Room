package com.CoffeShop

import android.util.Base64
import java.security.KeyFactory
import java.security.SecureRandom
import java.security.spec.MGF1ParameterSpec
import java.security.spec.X509EncodedKeySpec
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.OAEPParameterSpec
import javax.crypto.spec.PSource
import javax.crypto.spec.SecretKeySpec

object DebugEnvelope {
    private const val PUBLIC_KEY = "MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAqojwNr78frLSJVQS8wRUvDhF55qyq0k/Gz5ECuDOqhXZlKBFEwktiKOwrgc4IoYBSs6ribDNfweqvgnL1h6idndpEaVgEurGhbWAWwuN+vfX2fXe8hrRNpkiNIyRqdDkA2hFM2wrpqPQM58+D9dRG464wYscziMferq2gekrixGKfEUFRwzq6oToYX9Fymx+nHL2BEyMQHx9XjOkwfHLf//FGKFF+BavfS6nzOuDyEDJJdK9RlaWP40MsTLuDRNI1j82z0nVC38oHToElF19ZTpetSJEyUyjm7QqV7iHhzGCpqAjGHrHKIS0IKWMz6eDBO8/tRNTyHU4MvhG0HWleZAmBJKzW5yBRHFOVg5AYiyb3iHc/8tKs3qqEwp2+5aLcCvEpPXqT8RK6W7NCpNZ67JWf9v6Qgmz2WET1aCvlnAzdj6RIzU6+22ns/U3qktDFG+h/hKV9ELAVH/p04a2fatGbY9xitAh+z3V6u33vbtcVyBd1fhWOmV9NmbqZORrAgMBAAE="
    private val publicKey by lazy {
        KeyFactory.getInstance("RSA").generatePublic(
            X509EncodedKeySpec(Base64.decode(PUBLIC_KEY, Base64.NO_WRAP)))
    }

    fun seal(json: String): String {
        val random = SecureRandom()
        val key = ByteArray(32).also { random.nextBytes(it) }
        val nonce = ByteArray(12).also { random.nextBytes(it) }
        val wrap = Cipher.getInstance("RSA/ECB/OAEPPadding")
        wrap.init(Cipher.ENCRYPT_MODE, publicKey, OAEPParameterSpec(
            "SHA-256", "MGF1", MGF1ParameterSpec.SHA256, PSource.PSpecified.DEFAULT))
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))
        return Base64.encodeToString(wrap.doFinal(key) + nonce +
            cipher.doFinal(json.toByteArray(Charsets.UTF_8)), Base64.NO_WRAP)
    }
}
