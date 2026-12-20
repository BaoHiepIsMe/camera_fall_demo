import 'package:flutter/material.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import 'package:camera_fall_demo/cubit/monitor_cubit.dart';
import 'package:camera_fall_demo/screens/camera_list_screen.dart';
import 'package:camera_fall_demo/screens/connect_screen.dart';
import 'package:camera_fall_demo/widgets/fall_widgets.dart';

void main() => runApp(const DemoApp());

class DemoApp extends StatefulWidget {
  const DemoApp({super.key});

  @override
  State<DemoApp> createState() => _DemoAppState();
}

class _DemoAppState extends State<DemoApp> {
  final _navigatorKey = GlobalKey<NavigatorState>();

  @override
  Widget build(BuildContext context) {
    return BlocProvider(
      create: (_) => MonitorCubit(),
      child: MaterialApp(
        title: 'SafeNet Fall Demo',
        navigatorKey: _navigatorKey,
        debugShowCheckedModeBanner: false,
        theme: ThemeData(
          colorSchemeSeed: const Color(0xFF0D9488),
          useMaterial3: true,
        ),
        // A suspected fall from any camera is shown on whatever screen is open.
        builder: (context, child) => BlocListener<MonitorCubit, MonitorState>(
          listenWhen: (prev, next) =>
              next.pendingAlert != null &&
              prev.pendingAlert != next.pendingAlert,
          listener: (context, state) {
            final navContext = _navigatorKey.currentContext;
            if (navContext != null) {
              showFallAlert(navContext, state.pendingAlert!);
            }
          },
          child: child ?? const SizedBox.shrink(),
        ),
        home: BlocSelector<MonitorCubit, MonitorState, bool>(
          selector: (state) => state.connected,
          builder: (context, connected) =>
              connected ? const CameraListScreen() : const ConnectScreen(),
        ),
      ),
    );
  }
}
