import 'package:flutter/material.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import 'package:camera_fall_demo/cubit/monitor_cubit.dart';
import 'package:camera_fall_demo/data/demo_api.dart';
import 'package:camera_fall_demo/widgets/fall_widgets.dart';

/// Live view and alerts of a single camera.
class MonitorScreen extends StatefulWidget {
  const MonitorScreen({super.key, required this.cameraId});

  final String cameraId;

  @override
  State<MonitorScreen> createState() => _MonitorScreenState();
}

class _MonitorScreenState extends State<MonitorScreen> {
  late final MonitorCubit _cubit;

  @override
  void initState() {
    super.initState();
    _cubit = context.read<MonitorCubit>()..selectCamera(widget.cameraId);
  }

  @override
  void dispose() {
    _cubit.selectCamera(null);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return BlocConsumer<MonitorCubit, MonitorState>(
      // The camera was removed (from here or elsewhere): leave this screen.
      listenWhen: (prev, next) =>
          next.camerasLoaded && next.cameraById(widget.cameraId) == null,
      listener: (context, state) => Navigator.of(context).maybePop(),
      builder: (context, state) {
        final camera = state.cameraById(widget.cameraId);
        final events = state.events
            .where((e) => e.cameraId == widget.cameraId)
            .toList();
        return Scaffold(
          appBar: AppBar(title: Text(camera?.name ?? 'Camera')),
          body: SafeArea(
            child: ListView(
              padding: const EdgeInsets.all(12),
              children: [
                _LiveView(state: state),
                const SizedBox(height: 10),
                _StatusRow(camera: camera),
                const SizedBox(height: 10),
                OutlinedButton.icon(
                  onPressed: () => _cubit.triggerTest(widget.cameraId),
                  icon: const Icon(Icons.bug_report_outlined),
                  label: const Text('Giả lập cảnh báo (kiểm thử app)'),
                ),
                const SizedBox(height: 16),
                const Text(
                  'Lịch sử cảnh báo',
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 8),
                if (events.isEmpty)
                  const Padding(
                    padding: EdgeInsets.all(16),
                    child: Text('Chưa có cảnh báo nào.'),
                  )
                else
                  for (final e in events)
                    EventTile(event: e, showCamera: false),
              ],
            ),
          ),
        );
      },
    );
  }
}

class _LiveView extends StatelessWidget {
  const _LiveView({required this.state});

  final MonitorState state;

  @override
  Widget build(BuildContext context) {
    return ClipRRect(
      borderRadius: BorderRadius.circular(12),
      child: AspectRatio(
        aspectRatio: 16 / 9,
        child: ColoredBox(
          color: Colors.black,
          child: Stack(
            fit: StackFit.expand,
            children: [
              if (state.frame != null)
                Image.memory(
                  state.frame!,
                  gaplessPlayback: true,
                  fit: BoxFit.contain,
                )
              else
                const Center(child: CircularProgressIndicator()),
              if (!state.reachable)
                const ColoredBox(
                  color: Colors.black54,
                  child: Center(
                    child: Text(
                      'Mất kết nối, đang thử lại…',
                      style: TextStyle(color: Colors.white),
                    ),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }
}

class _StatusRow extends StatelessWidget {
  const _StatusRow({required this.camera});

  final CameraInfo? camera;

  @override
  Widget build(BuildContext context) {
    final cam = camera;
    final (label, color) = stateStyle(
      cam?.state ?? 'normal',
      online: cam?.sourceOk ?? true,
    );
    return Wrap(
      spacing: 8,
      runSpacing: 4,
      children: [
        Chip(
          avatar: Icon(Icons.circle, size: 12, color: color),
          label: Text(label),
        ),
        Chip(label: Text('Số người: ${cam?.people ?? 0}')),
        Chip(label: Text('FPS server: ${cam?.fps.toStringAsFixed(1) ?? '-'}')),
      ],
    );
  }
}
