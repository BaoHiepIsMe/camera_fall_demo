// Optional integration test against a running demo server that has at least
// one camera (start it with `python server.py --source some_video.mp4`).
// Run: set DEMO_SERVER=http://localhost:8000 then `flutter test test/live_server_test.dart`
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import 'package:camera_fall_demo/data/demo_api.dart';

void main() {
  final server = Platform.environment['DEMO_SERVER'];

  test(
    'api talks to the live server',
    () async {
      HttpOverrides.global = null; // allow real sockets inside flutter_test
      final api = DemoApi(baseUrl: server!);

      final health = await api.health();
      expect(health['ok'], true);

      final cameras = await api.cameras();
      expect(cameras, isNotEmpty);
      final camera = cameras.first;
      expect(camera.sourceOk, true);

      final frame = await api.snapshot(camera.id);
      expect(frame.length, greaterThan(1000));
      expect(frame[0], 0xFF); // JPEG magic bytes
      expect(frame[1], 0xD8);

      await api.triggerTestEvent(camera.id);
      final events = await api.events();
      expect(events, isNotEmpty);
      expect(events.last.manualTest, true);
      expect(events.last.cameraId, camera.id);

      await api.sendFeedback(events.last.id, 'confirmed');
      final after = await api.events();
      expect(after.last.label, 'confirmed');

      final brands = await api.brands();
      expect(brands.map((b) => b.id), contains('dahua'));
      api.close();
    },
    skip: server == null ? 'set DEMO_SERVER to run' : false,
  );
}
