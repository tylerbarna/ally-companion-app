package expo.modules.allytls

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.IBinder
import android.util.Base64
import expo.modules.kotlin.Promise
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

class AllyTransferForegroundService : Service() {
  override fun onBind(intent: Intent?): IBinder? = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    val title = intent?.getStringExtra(EXTRA_TITLE) ?: "Ally Companion Transfer"
    val message = intent?.getStringExtra(EXTRA_MESSAGE) ?: "Transferring files over pinned TLS"
    val channelId = "ally_companion_data_sync"
    val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
      val channel = NotificationChannel(
        channelId,
        "File Transfers",
        NotificationManager.IMPORTANCE_LOW
      )
      manager.createNotificationChannel(channel)
    }

    val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
      Notification.Builder(this, channelId)
    } else {
      @Suppress("DEPRECATION")
      Notification.Builder(this)
    }
    val notification = builder
      .setContentTitle(title)
      .setContentText(message)
      .setSmallIcon(android.R.drawable.stat_sys_upload)
      .setOngoing(true)
      .build()

    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
      startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
    } else {
      startForeground(NOTIFICATION_ID, notification)
    }
    return START_NOT_STICKY
  }

  companion object {
    const val NOTIFICATION_ID = 8766
    const val EXTRA_TITLE = "title"
    const val EXTRA_MESSAGE = "message"
  }
}

private class SpkiPinningTrustManager(rawPin: String) : X509TrustManager {
  private val expectedSpkiB64Url: String = normalizePin(rawPin)
  @Volatile
  var lastVerifiedSpki: String = ""
    private set

  override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
    throw CertificateException("Client trust checks are not supported")
  }

  override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
    if (chain.isNullOrEmpty()) {
      throw CertificateException("TLS_PIN_MISMATCH: Server presented empty certificate chain")
    }
    val spkiDer = chain[0].publicKey?.encoded
      ?: throw CertificateException("TLS_PIN_MISMATCH: Certificate missing SubjectPublicKeyInfo")
    val digest = MessageDigest.getInstance("SHA-256").digest(spkiDer)
    val actualB64Url = Base64.encodeToString(
      digest,
      Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING
    )

    val matches = expectedSpkiB64Url.isNotEmpty() && MessageDigest.isEqual(
      expectedSpkiB64Url.toByteArray(Charsets.UTF_8),
      actualB64Url.toByteArray(Charsets.UTF_8)
    )
    if (!matches) {
      throw CertificateException(
        "TLS_PIN_MISMATCH: expected $expectedSpkiB64Url, got $actualB64Url"
      )
    }
    lastVerifiedSpki = actualB64Url
  }

  override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()

  fun matchesPeerCertificate(cert: X509Certificate): Boolean {
    val spkiDer = cert.publicKey?.encoded ?: return false
    val digest = MessageDigest.getInstance("SHA-256").digest(spkiDer)
    val actualB64Url = Base64.encodeToString(
      digest,
      Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING
    )
    return expectedSpkiB64Url.isNotEmpty() && MessageDigest.isEqual(
      expectedSpkiB64Url.toByteArray(Charsets.UTF_8),
      actualB64Url.toByteArray(Charsets.UTF_8)
    )
  }

  companion object {
    fun normalizePin(pin: String): String =
      pin.trim().replace('+', '-').replace('/', '_').trimEnd('=')
  }
}

class AllyTlsModule : Module() {
  private fun buildPinnedClient(
    pinnedSpki: String,
    timeoutMs: Long
  ): Pair<OkHttpClient, SpkiPinningTrustManager> {
    val trustManager = SpkiPinningTrustManager(pinnedSpki)
    val sslContext = SSLContext.getInstance("TLS")
    sslContext.init(null, arrayOf(trustManager), SecureRandom())

    val client = OkHttpClient.Builder()
      .sslSocketFactory(sslContext.socketFactory, trustManager)
      .hostnameVerifier { _, session ->
        val peer = session.peerCertificates.firstOrNull() as? X509Certificate
        peer != null && trustManager.matchesPeerCertificate(peer)
      }
      .connectTimeout(timeoutMs, TimeUnit.MILLISECONDS)
      .readTimeout(timeoutMs, TimeUnit.MILLISECONDS)
      .writeTimeout(timeoutMs, TimeUnit.MILLISECONDS)
      .retryOnConnectionFailure(false)
      // Signed headers must only ever reach the pinned endpoint the caller named.
      .followRedirects(false)
      .followSslRedirects(false)
      .build()

    return Pair(client, trustManager)
  }

  private fun bytesToHex(bytes: ByteArray): String =
    bytes.joinToString("") { "%02x".format(it) }

  override fun definition() = ModuleDefinition {
    Name("AllyTls")

    AsyncFunction("pinnedRequest") { options: Map<String, Any?>, promise: Promise ->
      try {
        val url = (options["url"] as? String) ?: throw IllegalArgumentException("Missing url")
        require(url.lowercase().startsWith("https://")) { "Pinned TLS requires https:// URL" }
        val method = ((options["method"] as? String) ?: "GET").uppercase()
        val pinnedSpki = (options["pinnedSpkiSha256"] as? String) ?: ""
        val timeoutMs = ((options["timeoutMs"] as? Number)?.toLong() ?: 15_000L).coerceAtLeast(500L)
        @Suppress("UNCHECKED_CAST")
        val headers = (options["headers"] as? Map<String, String>) ?: emptyMap()
        val bodyBase64 = options["bodyBase64"] as? String

        val (client, trustManager) = buildPinnedClient(pinnedSpki, timeoutMs)
        val reqBuilder = Request.Builder().url(url)
        headers.forEach { (k, v) -> reqBuilder.header(k, v) }

        val bodyBytes = if (!bodyBase64.isNullOrEmpty()) {
          Base64.decode(bodyBase64, Base64.DEFAULT)
        } else {
          null
        }
        val mediaType = (headers["Content-Type"] ?: "application/json").toMediaType()
        when (method) {
          "GET" -> reqBuilder.get()
          "DELETE" -> if (bodyBytes != null) {
            reqBuilder.delete(bodyBytes.toRequestBody(mediaType))
          } else {
            reqBuilder.delete()
          }
          else -> reqBuilder.method(method, (bodyBytes ?: ByteArray(0)).toRequestBody(mediaType))
        }

        client.newCall(reqBuilder.build()).execute().use { resp ->
          val respBytes = resp.body?.bytes() ?: ByteArray(0)
          val outHeaders = mutableMapOf<String, String>()
          resp.headers.names().forEach { name ->
            outHeaders[name.lowercase()] = resp.headers.values(name).joinToString(", ")
          }
          promise.resolve(
            mapOf(
              "status" to resp.code,
              "headers" to outHeaders,
              "bodyBase64" to Base64.encodeToString(respBytes, Base64.NO_WRAP),
              "peerSpkiSha256" to trustManager.lastVerifiedSpki
            )
          )
        }
      } catch (err: Throwable) {
        promise.reject("ALLY_TLS_ERROR", err.message ?: "Pinned TLS request failed", err)
      }
    }

    AsyncFunction("uploadChunkPinned") { options: Map<String, Any?>, promise: Promise ->
      try {
        val url = (options["url"] as? String) ?: throw IllegalArgumentException("Missing url")
        require(url.lowercase().startsWith("https://")) { "Pinned TLS requires https:// URL" }
        val pinnedSpki = (options["pinnedSpkiSha256"] as? String) ?: ""
        val expectedShaHex = ((options["expectedChunkSha256Hex"] as? String) ?: "").lowercase()
        val timeoutMs = ((options["timeoutMs"] as? Number)?.toLong() ?: 60_000L).coerceAtLeast(1000L)
        @Suppress("UNCHECKED_CAST")
        val headers = (options["headers"] as? Map<String, String>) ?: emptyMap()

        val chunkBase64 = options["chunkBase64"] as? String
        val fileUri = options["fileUri"] as? String
        val offset = (options["offsetBytes"] as? Number)?.toLong() ?: 0L
        val explicitLen = (options["lengthBytes"] as? Number)?.toLong()

        val requestBody: RequestBody = if (!chunkBase64.isNullOrEmpty()) {
          val raw = Base64.decode(chunkBase64, Base64.DEFAULT)
          val actualHex = bytesToHex(MessageDigest.getInstance("SHA-256").digest(raw))
          require(expectedShaHex.isEmpty() || actualHex == expectedShaHex) {
            "Local chunk SHA-256 mismatch: expected $expectedShaHex, computed $actualHex"
          }
          raw.toRequestBody("application/octet-stream".toMediaType())
        } else if (!fileUri.isNullOrEmpty()) {
          val file = resolveLocalFile(fileUri)
          val length = explicitLen ?: (file.length() - offset).coerceAtLeast(0L)

          // Verify slice digest before streaming onto wire
          val digest = MessageDigest.getInstance("SHA-256")
          RandomAccessFile(file, "r").use { raf ->
            raf.seek(offset)
            val buf = ByteArray(64 * 1024)
            var remaining = length
            while (remaining > 0) {
              val read = raf.read(buf, 0, minOf(buf.size.toLong(), remaining).toInt())
              if (read <= 0) break
              digest.update(buf, 0, read)
              remaining -= read
            }
          }
          val actualHex = bytesToHex(digest.digest())
          require(expectedShaHex.isEmpty() || actualHex == expectedShaHex) {
            "Local chunk SHA-256 mismatch: expected $expectedShaHex, computed $actualHex"
          }

          object : RequestBody() {
            override fun contentType() = "application/octet-stream".toMediaType()
            override fun contentLength() = length
            override fun writeTo(sink: BufferedSink) {
              RandomAccessFile(file, "r").use { raf ->
                raf.seek(offset)
                val buf = ByteArray(64 * 1024)
                var remaining = length
                while (remaining > 0) {
                  val read = raf.read(buf, 0, minOf(buf.size.toLong(), remaining).toInt())
                  if (read <= 0) break
                  sink.write(buf, 0, read)
                  remaining -= read
                }
              }
            }
          }
        } else {
          throw IllegalArgumentException("Either chunkBase64 or fileUri is required")
        }

        val (client, trustManager) = buildPinnedClient(pinnedSpki, timeoutMs)
        val reqBuilder = Request.Builder().url(url).put(requestBody)
        headers.forEach { (k, v) -> reqBuilder.header(k, v) }
        reqBuilder.header("Content-Type", "application/octet-stream")
        if (expectedShaHex.isNotEmpty()) {
          reqBuilder.header("X-Chunk-Sha256", expectedShaHex)
        }

        client.newCall(reqBuilder.build()).execute().use { resp ->
          val respText = resp.body?.string() ?: ""
          val outHeaders = mutableMapOf<String, String>()
          resp.headers.names().forEach { name ->
            outHeaders[name.lowercase()] = resp.headers.values(name).joinToString(", ")
          }
          promise.resolve(
            mapOf(
              "status" to resp.code,
              "headers" to outHeaders,
              "bodyText" to respText,
              "peerSpkiSha256" to trustManager.lastVerifiedSpki
            )
          )
        }
      } catch (err: Throwable) {
        promise.reject("ALLY_TLS_UPLOAD_ERROR", err.message ?: "Chunk upload failed", err)
      }
    }

    AsyncFunction("downloadRangePinned") { options: Map<String, Any?>, promise: Promise ->
      try {
        val url = (options["url"] as? String) ?: throw IllegalArgumentException("Missing url")
        require(url.lowercase().startsWith("https://")) { "Pinned TLS requires https:// URL" }
        val pinnedSpki = (options["pinnedSpkiSha256"] as? String) ?: ""
        val timeoutMs = ((options["timeoutMs"] as? Number)?.toLong() ?: 60_000L).coerceAtLeast(1000L)
        @Suppress("UNCHECKED_CAST")
        val headers = (options["headers"] as? Map<String, String>) ?: emptyMap()
        val startByte = (options["startByte"] as? Number)?.toLong()
        val endByte = (options["endByte"] as? Number)?.toLong()
        val destinationUri = options["destinationUri"] as? String

        val (client, trustManager) = buildPinnedClient(pinnedSpki, timeoutMs)
        val reqBuilder = Request.Builder().url(url).get()
        headers.forEach { (k, v) -> reqBuilder.header(k, v) }
        if (startByte != null) {
          val endPart = endByte?.toString() ?: ""
          reqBuilder.header("Range", "bytes=$startByte-$endPart")
        }

        client.newCall(reqBuilder.build()).execute().use { resp ->
          val digest = MessageDigest.getInstance("SHA-256")
          val memoryOut = ByteArrayOutputStream()
          resp.body?.byteStream()?.use { stream ->
            val buf = ByteArray(64 * 1024)
            while (true) {
              val read = stream.read(buf)
              if (read <= 0) break
              digest.update(buf, 0, read)
              memoryOut.write(buf, 0, read)
            }
          }

          val chunkBytes = memoryOut.toByteArray()
          val shouldWriteDest = !destinationUri.isNullOrEmpty() && (resp.code == 200 || resp.code == 206)
          if (shouldWriteDest) {
            val destFile = resolveLocalFile(destinationUri!!)
            destFile.parentFile?.mkdirs()
            val writeOffset = if (resp.code == 206 && startByte != null && startByte > 0L) startByte else 0L
            RandomAccessFile(destFile, "rw").use { raf ->
              raf.setLength(writeOffset)
              raf.seek(writeOffset)
              raf.write(chunkBytes)
            }
          }

          val shaHex = bytesToHex(digest.digest())
          val outHeaders = mutableMapOf<String, String>()
          resp.headers.names().forEach { name ->
            outHeaders[name.lowercase()] = resp.headers.values(name).joinToString(", ")
          }
          val encodedBody = if (shouldWriteDest) {
            ""
          } else {
            Base64.encodeToString(chunkBytes, Base64.NO_WRAP)
          }
          promise.resolve(
            mapOf(
              "status" to resp.code,
              "headers" to outHeaders,
              "bodyBase64" to encodedBody,
              "bytesWritten" to chunkBytes.size,
              "sha256Hex" to shaHex,
              "peerSpkiSha256" to trustManager.lastVerifiedSpki
            )
          )
        }
      } catch (err: Throwable) {
        promise.reject("ALLY_TLS_DOWNLOAD_ERROR", err.message ?: "Range download failed", err)
      }
    }

    AsyncFunction("startForegroundTransferService") { title: String, message: String ->
      val ctx = appContext.reactContext
      if (ctx != null) {
        val intent = Intent(ctx, AllyTransferForegroundService::class.java).apply {
          putExtra(AllyTransferForegroundService.EXTRA_TITLE, title)
          putExtra(AllyTransferForegroundService.EXTRA_MESSAGE, message)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
          ctx.startForegroundService(intent)
        } else {
          ctx.startService(intent)
        }
        mapOf("active" to true, "platform" to "android")
      } else {
        mapOf("active" to false, "platform" to "android")
      }
    }

    AsyncFunction("stopForegroundTransferService") {
      val ctx = appContext.reactContext
      if (ctx != null) {
        ctx.stopService(Intent(ctx, AllyTransferForegroundService::class.java))
      }
      mapOf("active" to false, "platform" to "android")
    }
  }

  private fun resolveLocalFile(rawUri: String): File {
    if (rawUri.startsWith("file://")) {
      val sanitized = rawUri.replace("#", "%23").replace("?", "%3F")
      val parsedPath = Uri.parse(sanitized).path
      if (!parsedPath.isNullOrEmpty()) {
        return File(parsedPath)
      }
      val stripped = rawUri.removePrefix("file://")
      return File(java.net.URLDecoder.decode(stripped, "UTF-8"))
    }
    return File(rawUri)
  }
}
