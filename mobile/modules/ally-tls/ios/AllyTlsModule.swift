import CryptoKit
import ExpoModulesCore
import Foundation
import Security

private enum AllyTlsError: LocalizedError {
  case invalidUrl(String)
  case pinMismatch(expected: String, actual: String)
  case fileSliceFailed(String)
  case checksumMismatch(expected: String, actual: String)

  var errorDescription: String? {
    switch self {
    case .invalidUrl(let url):
      return "Invalid HTTPS URL: \(url)"
    case .pinMismatch(let expected, let actual):
      return "TLS_PIN_MISMATCH: expected \(expected), got \(actual)"
    case .fileSliceFailed(let reason):
      return "Failed reading upload file slice: \(reason)"
    case .checksumMismatch(let expected, let actual):
      return "Local chunk SHA-256 mismatch: expected \(expected), computed \(actual)"
    }
  }
}

private func resolveLocalFileUrl(_ rawUri: String) -> URL {
  if rawUri.hasPrefix("file://") {
    let sanitized = rawUri
      .replacingOccurrences(of: "#", with: "%23")
      .replacingOccurrences(of: "?", with: "%3F")
    if let parsed = URL(string: sanitized), parsed.isFileURL {
      return parsed
    }
    let stripped = String(rawUri.dropFirst("file://".count))
    let decoded = stripped.removingPercentEncoding ?? stripped
    return URL(fileURLWithPath: decoded)
  }
  return URL(fileURLWithPath: rawUri)
}

private enum SpkiExtractor {
  // Standard ASN.1 SubjectPublicKeyInfo header for uncompressed ECDSA P-256 keys (26 bytes)
  private static let ecP256SpkiPrefix = Data([
    0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x02, 0x01,
    0x06, 0x08, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
  ])

  // Standard ASN.1 SubjectPublicKeyInfo header for RSA-2048 PKCS#1 public keys (24 bytes)
  private static let rsa2048SpkiPrefix = Data([
    0x30, 0x82, 0x01, 0x22, 0x30, 0x0D, 0x06, 0x09, 0x2A, 0x86, 0x48, 0x86, 0xF7,
    0x0D, 0x01, 0x01, 0x01, 0x05, 0x00, 0x03, 0x82, 0x01, 0x0F, 0x00,
  ])

  static func spkiSha256Base64Url(for certificate: SecCertificate) -> String? {
    let certDer = SecCertificateCopyData(certificate) as Data
    if let parsedSpki = extractSubjectPublicKeyInfoFromCertDer(certDer) {
      return sha256Base64Url(parsedSpki)
    }

    guard let pubKey = SecCertificateCopyKey(certificate),
          let rawKey = SecKeyCopyExternalRepresentation(pubKey, nil) as Data?,
          let attrs = SecKeyCopyAttributes(pubKey) as? [CFString: Any],
          let keyType = attrs[kSecAttrKeyType] as? String
    else {
      return nil
    }

    let keySize = attrs[kSecAttrKeySizeInBits] as? Int ?? 0
    if keyType == (kSecAttrKeyTypeECSECPrimeRandom as String), keySize == 256 {
      return sha256Base64Url(ecP256SpkiPrefix + rawKey)
    }
    if keyType == (kSecAttrKeyTypeRSA as String), keySize == 2048 {
      return sha256Base64Url(rsa2048SpkiPrefix + rawKey)
    }
    return nil
  }

  /// Parses X.509 Certificate -> TBSCertificate -> SubjectPublicKeyInfo exact DER slice.
  private static func extractSubjectPublicKeyInfoFromCertDer(_ data: Data) -> Data? {
    guard let certChildren = parseDerSequenceChildren(data, offset: 0),
          let tbsRange = certChildren.first,
          let tbsChildren = parseDerSequenceChildren(data, offset: tbsRange.lowerBound)
    else {
      return nil
    }

    var idx = 0
    if idx < tbsChildren.count, data[tbsChildren[idx].lowerBound] == 0xA0 {
      idx += 1 // Explicit [0] Version present
    }
    let spkiIndex = idx + 5 // serial, signature, issuer, validity, subject, subjectPublicKeyInfo
    guard spkiIndex < tbsChildren.count else {
      return nil
    }
    return data.subdata(in: tbsChildren[spkiIndex])
  }

  private static func parseDerSequenceChildren(_ data: Data, offset: Int) -> [Range<Int>]? {
    guard let outer = readDerTlv(data, at: offset), outer.tag == 0x30 else {
      return nil
    }
    var cursor = outer.valueRange.lowerBound
    let end = outer.valueRange.upperBound
    var children: [Range<Int>] = []
    while cursor < end {
      guard let child = readDerTlv(data, at: cursor) else {
        return nil
      }
      children.append(child.fullRange)
      cursor = child.fullRange.upperBound
    }
    return children
  }

  private static func readDerTlv(
    _ data: Data,
    at index: Int
  ) -> (tag: UInt8, valueRange: Range<Int>, fullRange: Range<Int>)? {
    guard index + 2 <= data.count else { return nil }
    let tag = data[index]
    let lenByte = data[index + 1]
    var cursor = index + 2
    var length = 0

    if (lenByte & 0x80) == 0 {
      length = Int(lenByte)
    } else {
      let octets = Int(lenByte & 0x7F)
      guard octets > 0, octets <= 4, cursor + octets <= data.count else { return nil }
      for i in 0..<octets {
        length = (length << 8) | Int(data[cursor + i])
      }
      cursor += octets
    }
    guard length >= 0, cursor + length <= data.count else { return nil }
    return (tag, cursor..<(cursor + length), index..<(cursor + length))
  }

  static func sha256Base64Url(_ data: Data) -> String {
    let digest = SHA256.hash(data: data)
    return Data(digest)
      .base64EncodedString()
      .replacingOccurrences(of: "+", with: "-")
      .replacingOccurrences(of: "/", with: "_")
      .replacingOccurrences(of: "=", with: "")
  }

  static func constantTimeEquals(_ a: String, _ b: String) -> Bool {
    let lhs = Array(a.utf8)
    let rhs = Array(b.utf8)
    guard !lhs.isEmpty, lhs.count == rhs.count else { return false }
    var diff: UInt8 = 0
    for i in 0..<lhs.count {
      diff |= lhs[i] ^ rhs[i]
    }
    return diff == 0
  }
}

private final class PinnedUrlSessionDelegate: NSObject, URLSessionDelegate, URLSessionTaskDelegate {
  let expectedSpkiSha256: String
  private(set) var peerSpkiSha256: String = ""
  private(set) var mismatchError: AllyTlsError?

  init(expectedSpkiSha256: String) {
    self.expectedSpkiSha256 = expectedSpkiSha256
      .trimmingCharacters(in: .whitespacesAndNewlines)
      .replacingOccurrences(of: "+", with: "-")
      .replacingOccurrences(of: "/", with: "_")
      .replacingOccurrences(of: "=", with: "")
  }

  func urlSession(
    _ session: URLSession,
    didReceive challenge: URLAuthenticationChallenge,
    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
  ) {
    guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
          let serverTrust = challenge.protectionSpace.serverTrust,
          let chain = SecTrustCopyCertificateChain(serverTrust) as? [SecCertificate],
          let leafCert = chain.first,
          let actualPin = SpkiExtractor.spkiSha256Base64Url(for: leafCert)
    else {
      self.mismatchError = .pinMismatch(expected: expectedSpkiSha256, actual: "missing")
      completionHandler(.cancelAuthenticationChallenge, nil)
      return
    }

    self.peerSpkiSha256 = actualPin
    if SpkiExtractor.constantTimeEquals(expectedSpkiSha256, actualPin) {
      completionHandler(.useCredential, URLCredential(trust: serverTrust))
    } else {
      self.mismatchError = .pinMismatch(expected: expectedSpkiSha256, actual: actualPin)
      completionHandler(.cancelAuthenticationChallenge, nil)
    }
  }

  // Signed headers must only ever reach the pinned endpoint the caller named, so a redirect is
  // returned to the caller as the 3xx response it is.
  func urlSession(
    _ session: URLSession,
    task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest,
    completionHandler: @escaping (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }
}

public final class AllyTlsModule: Module {
  public func definition() -> ModuleDefinition {
    Name("AllyTls")

    AsyncFunction("pinnedRequest") { (options: [String: Any]) async throws -> [String: Any] in
      guard let urlString = options["url"] as? String,
            let url = URL(string: urlString),
            url.scheme?.lowercased() == "https"
      else {
        throw AllyTlsError.invalidUrl(options["url"] as? String ?? "")
      }

      let method = (options["method"] as? String) ?? "GET"
      let pinnedSpki = (options["pinnedSpkiSha256"] as? String) ?? ""
      let headers = (options["headers"] as? [String: String]) ?? [:]
      let timeoutMs = (options["timeoutMs"] as? Double) ?? 15000.0

      var request = URLRequest(url: url)
      request.httpMethod = method
      request.timeoutInterval = max(1.0, timeoutMs / 1000.0)
      for (k, v) in headers {
        request.setValue(v, forHTTPHeaderField: k)
      }
      if let bodyB64 = options["bodyBase64"] as? String,
         !bodyB64.isEmpty,
         let bodyData = Data(base64Encoded: bodyB64) {
        request.httpBody = bodyData
      }

      let delegate = PinnedUrlSessionDelegate(expectedSpkiSha256: pinnedSpki)
      let config = URLSessionConfiguration.ephemeral
      config.waitsForConnectivity = false
      let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
      defer { session.finishTasksAndInvalidate() }

      do {
        let (data, response) = try await session.data(for: request)
        if let pinErr = delegate.mismatchError {
          throw pinErr
        }
        let httpResp = response as? HTTPURLResponse
        var outHeaders: [String: String] = [:]
        httpResp?.allHeaderFields.forEach { key, val in
          outHeaders[String(describing: key).lowercased()] = String(describing: val)
        }
        return [
          "status": httpResp?.statusCode ?? 0,
          "headers": outHeaders,
          "bodyBase64": data.base64EncodedString(),
          "peerSpkiSha256": delegate.peerSpkiSha256,
        ]
      } catch {
        if let pinErr = delegate.mismatchError {
          throw pinErr
        }
        throw error
      }
    }

    AsyncFunction("uploadChunkPinned") { (options: [String: Any]) async throws -> [String: Any] in
      guard let urlString = options["url"] as? String,
            let url = URL(string: urlString),
            url.scheme?.lowercased() == "https"
      else {
        throw AllyTlsError.invalidUrl(options["url"] as? String ?? "")
      }

      let pinnedSpki = (options["pinnedSpkiSha256"] as? String) ?? ""
      let expectedShaHex = ((options["expectedChunkSha256Hex"] as? String) ?? "").lowercased()
      let headers = (options["headers"] as? [String: String]) ?? [:]
      let timeoutMs = (options["timeoutMs"] as? Double) ?? 60000.0

      let payloadData: Data
      if let chunkB64 = options["chunkBase64"] as? String,
         let decoded = Data(base64Encoded: chunkB64) {
        payloadData = decoded
      } else if let fileUri = options["fileUri"] as? String {
        let fileUrl = resolveLocalFileUrl(fileUri)
        let handle = try FileHandle(forReadingFrom: fileUrl)
        defer { try? handle.close() }
        let offset = UInt64((options["offsetBytes"] as? Int) ?? 0)
        try handle.seek(toOffset: offset)
        if let len = options["lengthBytes"] as? Int {
          payloadData = try handle.read(upToCount: len) ?? Data()
        } else {
          payloadData = try handle.readToEnd() ?? Data()
        }
      } else {
        throw AllyTlsError.fileSliceFailed("Either chunkBase64 or fileUri is required")
      }

      let actualHex = SHA256.hash(data: payloadData)
        .map { String(format: "%02x", $0) }
        .joined()
      if !expectedShaHex.isEmpty && actualHex != expectedShaHex {
        throw AllyTlsError.checksumMismatch(expected: expectedShaHex, actual: actualHex)
      }

      // Write chunk to temp file so URLSession uploadTask streams reliably even under iOS background suspension
      let tempChunkUrl = FileManager.default.temporaryDirectory
        .appendingPathComponent("ally_chunk_\(UUID().uuidString).bin")
      try payloadData.write(to: tempChunkUrl, options: .atomic)
      defer { try? FileManager.default.removeItem(at: tempChunkUrl) }

      var request = URLRequest(url: url)
      request.httpMethod = "PUT"
      request.timeoutInterval = max(5.0, timeoutMs / 1000.0)
      for (k, v) in headers {
        request.setValue(v, forHTTPHeaderField: k)
      }
      request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
      request.setValue(actualHex, forHTTPHeaderField: "X-Chunk-Sha256")

      let delegate = PinnedUrlSessionDelegate(expectedSpkiSha256: pinnedSpki)
      let config = URLSessionConfiguration.ephemeral
      config.shouldUseExtendedBackgroundIdleMode = true
      let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
      defer { session.finishTasksAndInvalidate() }

      do {
        let (respData, response) = try await session.upload(for: request, fromFile: tempChunkUrl)
        if let pinErr = delegate.mismatchError {
          throw pinErr
        }
        let httpResp = response as? HTTPURLResponse
        var outHeaders: [String: String] = [:]
        httpResp?.allHeaderFields.forEach { key, val in
          outHeaders[String(describing: key).lowercased()] = String(describing: val)
        }
        return [
          "status": httpResp?.statusCode ?? 0,
          "headers": outHeaders,
          "bodyText": String(data: respData, encoding: .utf8) ?? "",
          "peerSpkiSha256": delegate.peerSpkiSha256,
        ]
      } catch {
        if let pinErr = delegate.mismatchError {
          throw pinErr
        }
        throw error
      }
    }

    AsyncFunction("downloadRangePinned") { (options: [String: Any]) async throws -> [String: Any] in
      guard let urlString = options["url"] as? String,
            let url = URL(string: urlString),
            url.scheme?.lowercased() == "https"
      else {
        throw AllyTlsError.invalidUrl(options["url"] as? String ?? "")
      }

      let pinnedSpki = (options["pinnedSpkiSha256"] as? String) ?? ""
      let headers = (options["headers"] as? [String: String]) ?? [:]
      let timeoutMs = (options["timeoutMs"] as? Double) ?? 60000.0

      var request = URLRequest(url: url)
      request.httpMethod = "GET"
      request.timeoutInterval = max(5.0, timeoutMs / 1000.0)
      for (k, v) in headers {
        request.setValue(v, forHTTPHeaderField: k)
      }
      if let startByte = options["startByte"] as? Int {
        if let endByte = options["endByte"] as? Int {
          request.setValue("bytes=\(startByte)-\(endByte)", forHTTPHeaderField: "Range")
        } else {
          request.setValue("bytes=\(startByte)-", forHTTPHeaderField: "Range")
        }
      }

      let delegate = PinnedUrlSessionDelegate(expectedSpkiSha256: pinnedSpki)
      let config = URLSessionConfiguration.ephemeral
      config.shouldUseExtendedBackgroundIdleMode = true
      let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
      defer { session.finishTasksAndInvalidate() }

      do {
        let (tempUrl, response) = try await session.download(for: request)
        if let pinErr = delegate.mismatchError {
          throw pinErr
        }
        let downloaded = try Data(contentsOf: tempUrl)
        let shaHex = SHA256.hash(data: downloaded)
          .map { String(format: "%02x", $0) }
          .joined()

        let httpResp = response as? HTTPURLResponse
        let statusCode = httpResp?.statusCode ?? 0
        let destUri = options["destinationUri"] as? String
        let hasDest = !(destUri?.isEmpty ?? true)
        let shouldWriteDest = (statusCode == 200 || statusCode == 206) && hasDest
        if shouldWriteDest, let destUri = destUri {
          let destUrl = resolveLocalFileUrl(destUri)
          let parentUrl = destUrl.deletingLastPathComponent()
          try? FileManager.default.createDirectory(at: parentUrl, withIntermediateDirectories: true)
          let startByte = (options["startByte"] as? Int) ?? 0
          let writeOffset = (statusCode == 206 && startByte > 0) ? UInt64(startByte) : 0
          if writeOffset > 0, FileManager.default.fileExists(atPath: destUrl.path) {
            let handle = try FileHandle(forWritingTo: destUrl)
            defer { try? handle.close() }
            try handle.truncate(atOffset: writeOffset)
            try handle.seek(toOffset: writeOffset)
            try handle.write(contentsOf: downloaded)
          } else {
            try downloaded.write(to: destUrl, options: .atomic)
          }
        }

        var outHeaders: [String: String] = [:]
        httpResp?.allHeaderFields.forEach { key, val in
          outHeaders[String(describing: key).lowercased()] = String(describing: val)
        }
        return [
          "status": statusCode,
          "headers": outHeaders,
          "bodyBase64": shouldWriteDest ? "" : downloaded.base64EncodedString(),
          "bytesWritten": downloaded.count,
          "sha256Hex": shaHex,
          "peerSpkiSha256": delegate.peerSpkiSha256,
        ]
      } catch {
        if let pinErr = delegate.mismatchError {
          throw pinErr
        }
        throw error
      }
    }

    AsyncFunction("startForegroundTransferService") { (_: String, _: String) -> [String: Any] in
      return ["active": false, "platform": "ios"]
    }

    AsyncFunction("stopForegroundTransferService") { () -> [String: Any] in
      return ["active": false, "platform": "ios"]
    }
  }
}
