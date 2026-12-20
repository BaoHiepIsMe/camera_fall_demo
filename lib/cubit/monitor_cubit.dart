import 'dart:async';
import 'dart:typed_data';

import 'package:flutter_bloc/flutter_bloc.dart';

import 'package:camera_fall_demo/data/demo_api.dart';

class MonitorState {
  const MonitorState({
    this.connecting = false,
    this.connected = false,
    this.reachable = true,
    this.cameras = const [],
    this.camerasLoaded = false,
    this.selectedCameraId,
    this.frame,
    this.events = const [],
    this.pendingAlert,
    this.error,
  });

  final bool connecting;
  final bool connected;

  /// False while polling fails after a successful connect.
  final bool reachable;

  final List<CameraInfo> cameras;

  /// True after the first successful camera list, so "no cameras" is not shown
  /// while still loading.
  final bool camerasLoaded;

  /// Camera whose live view is open (frames are only polled for this one).
  final String? selectedCameraId;
  final Uint8List? frame;
  final List<FallEventDto> events;
  final FallEventDto? pendingAlert;
  final String? error;

  CameraInfo? cameraById(String id) {
    for (final c in cameras) {
      if (c.id == id) return c;
    }
    return null;
  }

  MonitorState copyWith({
    bool? connecting,
    bool? connected,
    bool? reachable,
    List<CameraInfo>? cameras,
    bool? camerasLoaded,
    String? selectedCameraId,
    bool clearSelected = false,
    Uint8List? frame,
    bool clearFrame = false,
    List<FallEventDto>? events,
    FallEventDto? pendingAlert,
    bool clearAlert = false,
    String? error,
    bool clearError = false,
  }) {
    return MonitorState(
      connecting: connecting ?? this.connecting,
      connected: connected ?? this.connected,
      reachable: reachable ?? this.reachable,
      cameras: cameras ?? this.cameras,
      camerasLoaded: camerasLoaded ?? this.camerasLoaded,
      selectedCameraId: clearSelected
          ? null
          : (selectedCameraId ?? this.selectedCameraId),
      frame: clearFrame ? null : (frame ?? this.frame),
      events: events ?? this.events,
      pendingAlert: clearAlert ? null : (pendingAlert ?? this.pendingAlert),
      error: clearError ? null : (error ?? this.error),
    );
  }
}

class MonitorCubit extends Cubit<MonitorState> {
  MonitorCubit() : super(const MonitorState());

  DemoApi? _api;
  Timer? _frameTimer;
  Timer? _slowTimer;
  bool _frameBusy = false;
  bool _slowBusy = false;
  int _lastSeenEventId = 0;
  bool _firstEventsLoad = true;

  DemoApi? get api => _api;

  Future<void> connect(String baseUrl, String token) async {
    await _teardown();
    emit(const MonitorState(connecting: true));
    final api = DemoApi(baseUrl: baseUrl, token: token);
    try {
      await api.health();
      await api.cameras(); // validates the token (health is public)
    } on Object catch (e) {
      api.close();
      emit(MonitorState(error: _describe(e)));
      return;
    }
    _api = api;
    _lastSeenEventId = 0;
    _firstEventsLoad = true;
    emit(const MonitorState(connected: true));
    _frameTimer = Timer.periodic(
      const Duration(milliseconds: 250),
      (_) => unawaited(_pollFrame()),
    );
    _slowTimer = Timer.periodic(
      const Duration(seconds: 1),
      (_) => unawaited(_pollSlow()),
    );
    unawaited(_pollSlow());
  }

  Future<void> disconnect() async {
    await _teardown();
    emit(const MonitorState());
  }

  /// Opens the live view of one camera, or closes it with null.
  void selectCamera(String? cameraId) {
    if (cameraId == null) {
      emit(state.copyWith(clearSelected: true, clearFrame: true));
    } else {
      emit(state.copyWith(selectedCameraId: cameraId, clearFrame: true));
    }
  }

  Future<void> refresh() => _pollSlow();

  Future<void> removeCamera(String cameraId) async {
    try {
      await _api?.deleteCamera(cameraId);
      await _pollSlow();
    } on Object catch (e) {
      emit(state.copyWith(error: _describe(e)));
    }
  }

  Future<void> triggerTest(String cameraId) async {
    try {
      await _api?.triggerTestEvent(cameraId);
      await _pollSlow();
    } on Object catch (e) {
      emit(state.copyWith(error: _describe(e)));
    }
  }

  Future<void> sendFeedback(FallEventDto event, String label) async {
    try {
      await _api?.sendFeedback(event.id, label);
      await _pollSlow();
    } on Object catch (e) {
      emit(state.copyWith(error: _describe(e)));
    }
  }

  void dismissAlert() => emit(state.copyWith(clearAlert: true));

  Future<void> _pollFrame() async {
    final api = _api;
    final cameraId = state.selectedCameraId;
    if (api == null || cameraId == null || _frameBusy) {
      return;
    }
    _frameBusy = true;
    try {
      final frame = await api.snapshot(cameraId);
      if (_api == api && state.selectedCameraId == cameraId) {
        emit(state.copyWith(frame: frame, reachable: true));
      }
    } on Object {
      if (_api == api && state.reachable) {
        emit(state.copyWith(reachable: false));
      }
    } finally {
      _frameBusy = false;
    }
  }

  Future<void> _pollSlow() async {
    final api = _api;
    if (api == null || _slowBusy) {
      return;
    }
    _slowBusy = true;
    try {
      final cameras = await api.cameras();
      final events = await api.events();
      if (_api != api) {
        return;
      }
      FallEventDto? alert;
      if (_firstEventsLoad) {
        // Events that already existed before connecting must not pop an alert.
        _firstEventsLoad = false;
      } else {
        for (final e in events) {
          if (e.id > _lastSeenEventId && e.label == null) alert = e;
        }
      }
      for (final e in events) {
        if (e.id > _lastSeenEventId) _lastSeenEventId = e.id;
      }
      emit(
        state.copyWith(
          cameras: cameras,
          camerasLoaded: true,
          events: events.reversed.toList(),
          pendingAlert: alert,
          reachable: true,
        ),
      );
    } on Object {
      if (_api == api && state.reachable) {
        emit(state.copyWith(reachable: false));
      }
    } finally {
      _slowBusy = false;
    }
  }

  Future<void> _teardown() async {
    _frameTimer?.cancel();
    _slowTimer?.cancel();
    _frameTimer = null;
    _slowTimer = null;
    _api?.close();
    _api = null;
  }

  String _describe(Object e) {
    if (e is DemoApiException) return e.message;
    if (e is TimeoutException) {
      return 'Hết thời gian chờ, kiểm tra địa chỉ server';
    }
    return 'Không kết nối được tới server';
  }

  @override
  Future<void> close() async {
    await _teardown();
    return super.close();
  }
}
