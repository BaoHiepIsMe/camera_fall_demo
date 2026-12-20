import 'dart:async';

import 'package:flutter_bloc/flutter_bloc.dart';

import 'package:camera_fall_demo/data/demo_api.dart';

enum SetupStep { pick, credentials, connecting, done }

class CameraSetupState {
  const CameraSetupState({
    this.step = SetupStep.pick,
    this.scanning = false,
    this.brands = const [],
    this.discovered = const [],
    this.host = '',
    this.brandId = 'other',
    this.result,
    this.error,
  });

  final SetupStep step;
  final bool scanning;
  final List<BrandInfo> brands;
  final List<DiscoveredCamera> discovered;
  final String host;
  final String brandId;

  /// Outcome of the last connect attempt.
  final ConnectResult? result;

  /// Problem talking to the server itself (not the camera).
  final String? error;

  BrandInfo? get brand {
    for (final b in brands) {
      if (b.id == brandId) return b;
    }
    return null;
  }

  CameraSetupState copyWith({
    SetupStep? step,
    bool? scanning,
    List<BrandInfo>? brands,
    List<DiscoveredCamera>? discovered,
    String? host,
    String? brandId,
    ConnectResult? result,
    bool clearResult = false,
    String? error,
    bool clearError = false,
  }) {
    return CameraSetupState(
      step: step ?? this.step,
      scanning: scanning ?? this.scanning,
      brands: brands ?? this.brands,
      discovered: discovered ?? this.discovered,
      host: host ?? this.host,
      brandId: brandId ?? this.brandId,
      result: clearResult ? null : (result ?? this.result),
      error: clearError ? null : (error ?? this.error),
    );
  }
}

class CameraSetupCubit extends Cubit<CameraSetupState> {
  CameraSetupCubit(this._api) : super(const CameraSetupState());

  final DemoApi _api;

  /// Loads the brand presets and scans the network.
  Future<void> start() async {
    emit(state.copyWith(scanning: true, clearError: true));
    try {
      final brands = await _api.brands();
      emit(state.copyWith(brands: brands));
      final found = await _api.discover();
      emit(state.copyWith(discovered: found, scanning: false));
    } on Object catch (e) {
      emit(state.copyWith(scanning: false, error: _describe(e)));
    }
  }

  Future<void> rescan() async {
    if (state.scanning) return;
    emit(state.copyWith(scanning: true, clearError: true));
    try {
      final found = await _api.discover();
      emit(state.copyWith(discovered: found, scanning: false));
    } on Object catch (e) {
      emit(state.copyWith(scanning: false, error: _describe(e)));
    }
  }

  /// Picks a camera (found by the scan, or typed by hand).
  void selectHost(String host, {String? brandId}) {
    final known = state.brands.any((b) => b.id == brandId);
    emit(
      state.copyWith(
        step: SetupStep.credentials,
        host: host.trim(),
        brandId: known ? brandId : 'other',
        clearResult: true,
        clearError: true,
      ),
    );
  }

  void selectBrand(String brandId) => emit(state.copyWith(brandId: brandId));

  void backToPick() => emit(
    state.copyWith(step: SetupStep.pick, clearResult: true, clearError: true),
  );

  void backToCredentials() => emit(
    state.copyWith(
      step: SetupStep.credentials,
      clearResult: true,
      clearError: true,
    ),
  );

  Future<void> connect({
    required String password,
    String? username,
    int? port,
    String? path,
  }) async {
    emit(
      state.copyWith(
        step: SetupStep.connecting,
        clearResult: true,
        clearError: true,
      ),
    );
    try {
      final result = await _api.connectCamera(
        brand: state.brandId,
        host: state.host,
        password: password,
        username: username,
        port: port,
        path: path,
      );
      emit(
        state.copyWith(
          step: result.ok ? SetupStep.done : SetupStep.credentials,
          result: result,
        ),
      );
    } on Object catch (e) {
      emit(state.copyWith(step: SetupStep.credentials, error: _describe(e)));
    }
  }

  String _describe(Object e) {
    if (e is DemoApiException) return e.message;
    if (e is TimeoutException) return 'Hết thời gian chờ server';
    return 'Không kết nối được tới server';
  }
}
