import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;

/// One camera connected to the server, with its live status.
class CameraInfo {
  const CameraInfo({
    required this.id,
    required this.name,
    required this.host,
    required this.sourceOk,
    required this.fps,
    required this.people,
    required this.state,
  });

  factory CameraInfo.fromJson(Map<String, dynamic> json) => CameraInfo(
    id: json['id'] as String,
    name: json['name'] as String,
    host: json['host'] as String? ?? '',
    sourceOk: json['sourceOk'] as bool? ?? false,
    fps: (json['fps'] as num? ?? 0).toDouble(),
    people: json['people'] as int? ?? 0,
    state: json['state'] as String? ?? 'normal',
  );

  final String id;
  final String name;
  final String host;
  final bool sourceOk;
  final double fps;
  final int people;

  /// 'alerted', 'candidate' or 'normal' (worst state across tracked people).
  final String state;
}

class FallEventDto {
  const FallEventDto({
    required this.id,
    required this.cameraId,
    required this.cameraName,
    required this.time,
    required this.label,
    required this.manualTest,
  });

  factory FallEventDto.fromJson(Map<String, dynamic> json) {
    final reason = json['reason'] as Map<String, dynamic>? ?? {};
    return FallEventDto(
      id: int.parse(json['id'] as String),
      cameraId: json['cameraId'] as String? ?? '',
      cameraName: json['cameraName'] as String? ?? '',
      time: DateTime.parse(json['time'] as String).toLocal(),
      label: json['label'] as String?,
      manualTest: reason['manualTest'] == true,
    );
  }

  final int id;
  final String cameraId;
  final String cameraName;
  final DateTime time;
  final String? label; // null | confirmed | false_alarm
  final bool manualTest;
}

class BrandInfo {
  const BrandInfo({
    required this.id,
    required this.name,
    required this.username,
    required this.port,
    required this.path,
    required this.passwordHint,
    required this.verified,
  });

  factory BrandInfo.fromJson(Map<String, dynamic> json) => BrandInfo(
    id: json['id'] as String,
    name: json['name'] as String,
    username: json['username'] as String? ?? '',
    port: json['port'] as int? ?? 554,
    path: json['path'] as String? ?? '/',
    passwordHint: json['passwordHint'] as String? ?? '',
    verified: json['verified'] as bool? ?? false,
  );

  final String id;
  final String name;
  final String username;
  final int port;
  final String path;
  final String passwordHint;
  final bool verified;
}

class DiscoveredCamera {
  const DiscoveredCamera({
    required this.ip,
    required this.brandId,
    required this.brandName,
    required this.evidence,
    required this.connected,
  });

  factory DiscoveredCamera.fromJson(Map<String, dynamic> json) =>
      DiscoveredCamera(
        ip: json['ip'] as String,
        brandId: json['brandId'] as String,
        brandName: json['brandName'] as String,
        evidence: json['evidence'] as String? ?? '',
        connected: json['connected'] as bool? ?? false,
      );

  final String ip;

  /// A [BrandInfo.id], or 'unknown'.
  final String brandId;
  final String brandName;
  final String evidence;

  /// Already added to the server.
  final bool connected;
}

class ConnectResult {
  const ConnectResult({
    required this.ok,
    required this.code,
    required this.message,
  });

  factory ConnectResult.fromJson(Map<String, dynamic> json) => ConnectResult(
    ok: json['ok'] as bool? ?? false,
    code: json['code'] as String? ?? 'error',
    message: json['message'] as String? ?? '',
  );

  final bool ok;
  final String code;
  final String message;
}

class DemoApi {
  DemoApi({required String baseUrl, this.token = ''})
    : baseUrl = baseUrl.trim().replaceAll(RegExp(r'/+$'), '');

  final String baseUrl;
  final String token;
  final http.Client _client = http.Client();

  static const _timeout = Duration(seconds: 4);

  Map<String, String> get headers => token.isEmpty ? {} : {'X-Token': token};

  Uri _uri(String path) => Uri.parse('$baseUrl$path');

  String eventImageUrl(int id) => '$baseUrl/events/$id/image.jpg';

  Future<http.Response> _get(String path, {Duration timeout = _timeout}) async {
    final res = await _client
        .get(_uri(path), headers: headers)
        .timeout(timeout);
    _check(res);
    return res;
  }

  Future<Map<String, dynamic>> health() async {
    final res = await _get('/health');
    return jsonDecode(res.body) as Map<String, dynamic>;
  }

  Future<List<CameraInfo>> cameras() async {
    final res = await _get('/cameras');
    final list =
        (jsonDecode(res.body) as Map<String, dynamic>)['cameras'] as List;
    return list
        .map((e) => CameraInfo.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  Future<Uint8List> snapshot(String cameraId) async {
    final res = await _get('/cameras/$cameraId/snapshot.jpg');
    return res.bodyBytes;
  }

  Future<List<FallEventDto>> events() async {
    final res = await _get('/events');
    final list =
        (jsonDecode(res.body) as Map<String, dynamic>)['events'] as List;
    return list
        .map((e) => FallEventDto.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  Future<void> sendFeedback(int id, String label) async {
    final res = await _client
        .post(
          _uri('/events/$id/feedback'),
          headers: {...headers, 'Content-Type': 'application/json'},
          body: jsonEncode({'label': label}),
        )
        .timeout(_timeout);
    _check(res);
  }

  Future<void> triggerTestEvent(String cameraId) async {
    final res = await _client
        .post(_uri('/cameras/$cameraId/debug/trigger'), headers: headers)
        .timeout(_timeout);
    _check(res);
  }

  Future<void> deleteCamera(String cameraId) async {
    final res = await _client
        .delete(_uri('/cameras/$cameraId'), headers: headers)
        .timeout(_timeout);
    _check(res);
  }

  Future<List<BrandInfo>> brands() async {
    final res = await _get('/brands');
    final list =
        (jsonDecode(res.body) as Map<String, dynamic>)['brands'] as List;
    return list
        .map((e) => BrandInfo.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  /// Scans the server's LAN; takes a few seconds.
  Future<List<DiscoveredCamera>> discover() async {
    final res = await _get('/discover', timeout: const Duration(seconds: 30));
    final list =
        (jsonDecode(res.body) as Map<String, dynamic>)['cameras'] as List;
    return list
        .map((e) => DiscoveredCamera.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  /// Logs in to a camera; the server starts analysing it when the login works.
  Future<ConnectResult> connectCamera({
    required String brand,
    required String host,
    required String password,
    int? port,
    String? username,
    String? path,
  }) async {
    final res = await _client
        .post(
          _uri('/cameras/connect'),
          headers: {...headers, 'Content-Type': 'application/json'},
          body: jsonEncode({
            'brand': brand,
            'host': host,
            'password': password,
            'port': ?port,
            'username': ?username,
            'path': ?path,
          }),
        )
        .timeout(const Duration(seconds: 40));
    if (res.statusCode == 422) {
      return const ConnectResult(
        ok: false,
        code: 'invalid',
        message:
            'Địa chỉ không hợp lệ. Nhập IP trong mạng nội bộ, ví dụ 192.168.1.20.',
      );
    }
    _check(res);
    return ConnectResult.fromJson(jsonDecode(res.body) as Map<String, dynamic>);
  }

  void close() => _client.close();

  void _check(http.Response res) {
    if (res.statusCode == 401) {
      throw const DemoApiException('Sai token');
    }
    if (res.statusCode >= 400) {
      throw DemoApiException('Server trả lỗi ${res.statusCode}');
    }
  }
}

class DemoApiException implements Exception {
  const DemoApiException(this.message);

  final String message;

  @override
  String toString() => message;
}
