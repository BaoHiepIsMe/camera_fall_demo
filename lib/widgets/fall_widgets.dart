import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import 'package:camera_fall_demo/cubit/monitor_cubit.dart';
import 'package:camera_fall_demo/data/demo_api.dart';

String hms(DateTime t) =>
    '${t.hour.toString().padLeft(2, '0')}:'
    '${t.minute.toString().padLeft(2, '0')}:'
    '${t.second.toString().padLeft(2, '0')}';

/// Label and color for a camera/person state ('alerted', 'candidate', 'normal').
(String, Color) stateStyle(String state, {bool online = true}) {
  if (!online) return ('Mất tín hiệu', Colors.grey);
  return switch (state) {
    'alerted' => ('Nghi té ngã', Colors.red),
    'candidate' => ('Đang kiểm tra…', Colors.orange),
    _ => ('Bình thường', Colors.green),
  };
}

/// Blocking alert with the event snapshot; the answer is sent as feedback.
Future<void> showFallAlert(BuildContext context, FallEventDto event) async {
  final cubit = context.read<MonitorCubit>();
  final api = cubit.api;
  HapticFeedback.heavyImpact();
  SystemSound.play(SystemSoundType.alert);
  await showDialog<void>(
    context: context,
    barrierDismissible: false,
    builder: (dialogContext) => AlertDialog(
      icon: const Icon(Icons.warning_amber_rounded, color: Colors.red),
      title: Text(event.manualTest ? 'Cảnh báo thử' : 'Nghi té ngã'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (api != null)
            ClipRRect(
              borderRadius: BorderRadius.circular(8),
              child: Image.network(
                api.eventImageUrl(event.id),
                headers: api.headers,
                errorBuilder: (_, _, _) => const SizedBox(
                  height: 80,
                  child: Center(child: Text('Không tải được ảnh')),
                ),
              ),
            ),
          const SizedBox(height: 8),
          Text(
            '${event.cameraName} · lúc ${hms(event.time)}.\n'
            'Đây là cảnh báo tự động, cần xác nhận.',
            textAlign: TextAlign.center,
          ),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () {
            cubit.sendFeedback(event, 'false_alarm');
            Navigator.of(dialogContext).pop();
          },
          child: const Text('Không phải té ngã'),
        ),
        FilledButton(
          onPressed: () {
            cubit.sendFeedback(event, 'confirmed');
            Navigator.of(dialogContext).pop();
          },
          child: const Text('Đúng, cần hỗ trợ'),
        ),
      ],
    ),
  );
  cubit.dismissAlert();
}

class EventTile extends StatelessWidget {
  const EventTile({super.key, required this.event, this.showCamera = true});

  final FallEventDto event;
  final bool showCamera;

  @override
  Widget build(BuildContext context) {
    final api = context.read<MonitorCubit>().api;
    final (text, color) = switch (event.label) {
      'confirmed' => ('Đã xác nhận', Colors.red),
      'false_alarm' => ('Báo nhầm', Colors.grey),
      _ => ('Chưa xác nhận', Colors.orange),
    };
    final title = event.manualTest ? 'Cảnh báo thử' : 'Nghi té ngã';
    return Card(
      child: ListTile(
        leading: api == null
            ? null
            : ClipRRect(
                borderRadius: BorderRadius.circular(6),
                child: Image.network(
                  api.eventImageUrl(event.id),
                  headers: api.headers,
                  width: 64,
                  height: 48,
                  fit: BoxFit.cover,
                  errorBuilder: (_, _, _) =>
                      const SizedBox(width: 64, height: 48),
                ),
              ),
        title: Text(
          showCamera
              ? '$title · ${event.cameraName}'
              : '$title lúc ${hms(event.time)}',
        ),
        subtitle: Text(
          showCamera ? '${hms(event.time)} · $text' : text,
          style: TextStyle(color: color),
        ),
      ),
    );
  }
}
