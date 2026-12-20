import 'package:flutter/material.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import 'package:camera_fall_demo/cubit/monitor_cubit.dart';
import 'package:camera_fall_demo/data/demo_api.dart';
import 'package:camera_fall_demo/screens/camera_setup_screen.dart';
import 'package:camera_fall_demo/screens/monitor_screen.dart';
import 'package:camera_fall_demo/widgets/fall_widgets.dart';

/// Home screen once connected to the server: the cameras already connected.
class CameraListScreen extends StatelessWidget {
  const CameraListScreen({super.key});

  Future<void> _add(BuildContext context) async {
    final added = await CameraSetupScreen.open(context);
    if (added == true && context.mounted) {
      await context.read<MonitorCubit>().refresh();
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('Camera của bạn'),
        actions: [
          IconButton(
            tooltip: 'Ngắt kết nối server',
            icon: const Icon(Icons.link_off),
            onPressed: () => context.read<MonitorCubit>().disconnect(),
          ),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: () => _add(context),
        icon: const Icon(Icons.add_a_photo_outlined),
        label: const Text('Thêm camera'),
      ),
      body: SafeArea(
        child: BlocBuilder<MonitorCubit, MonitorState>(
          builder: (context, state) {
            if (!state.camerasLoaded) {
              return const Center(child: CircularProgressIndicator());
            }
            if (state.cameras.isEmpty) {
              return _EmptyState(onAdd: () => _add(context));
            }
            return ListView(
              padding: const EdgeInsets.fromLTRB(12, 12, 12, 96),
              children: [
                if (!state.reachable)
                  const Padding(
                    padding: EdgeInsets.only(bottom: 8),
                    child: Text(
                      'Mất kết nối server, đang thử lại…',
                      style: TextStyle(color: Colors.red),
                    ),
                  ),
                for (final c in state.cameras) _CameraCard(camera: c),
                const SizedBox(height: 16),
                const Text(
                  'Cảnh báo gần đây',
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 8),
                if (state.events.isEmpty)
                  const Padding(
                    padding: EdgeInsets.all(16),
                    child: Text('Chưa có cảnh báo nào.'),
                  )
                else
                  for (final e in state.events) EventTile(event: e),
              ],
            );
          },
        ),
      ),
    );
  }
}

class _EmptyState extends StatelessWidget {
  const _EmptyState({required this.onAdd});

  final VoidCallback onAdd;

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Icon(Icons.videocam_off_outlined, size: 64),
            const SizedBox(height: 12),
            Text(
              'Chưa có camera nào',
              style: Theme.of(context).textTheme.titleMedium,
            ),
            const SizedBox(height: 4),
            const Text(
              'Thêm camera để xem hình và phát hiện té ngã.',
              textAlign: TextAlign.center,
            ),
            const SizedBox(height: 16),
            FilledButton.icon(
              onPressed: onAdd,
              icon: const Icon(Icons.add_a_photo_outlined),
              label: const Text('Thêm camera'),
            ),
          ],
        ),
      ),
    );
  }
}

class _CameraCard extends StatelessWidget {
  const _CameraCard({required this.camera});

  final CameraInfo camera;

  Future<void> _confirmRemove(BuildContext context) async {
    final cubit = context.read<MonitorCubit>();
    final ok = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Xoá camera?'),
        content: Text(
          '${camera.name} sẽ ngừng được theo dõi. Bạn phải nhập lại mật khẩu '
          'nếu thêm lại.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Huỷ'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('Xoá'),
          ),
        ],
      ),
    );
    if (ok == true) {
      await cubit.removeCamera(camera.id);
    }
  }

  @override
  Widget build(BuildContext context) {
    final (label, color) = stateStyle(camera.state, online: camera.sourceOk);
    return Card(
      child: ListTile(
        leading: Icon(Icons.videocam, color: color, size: 32),
        title: Text(camera.name),
        subtitle: Text(
          '$label · ${camera.people} người · ${camera.fps.toStringAsFixed(1)} fps',
          style: TextStyle(color: color),
        ),
        trailing: PopupMenuButton<String>(
          onSelected: (value) {
            if (value == 'remove') _confirmRemove(context);
          },
          itemBuilder: (_) => const [
            PopupMenuItem(value: 'remove', child: Text('Xoá camera')),
          ],
        ),
        onTap: () => Navigator.of(context).push(
          MaterialPageRoute<void>(
            builder: (_) => MonitorScreen(cameraId: camera.id),
          ),
        ),
      ),
    );
  }
}
