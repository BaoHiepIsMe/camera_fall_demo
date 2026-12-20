import 'package:flutter/material.dart';
import 'package:flutter_bloc/flutter_bloc.dart';

import 'package:camera_fall_demo/cubit/camera_setup_cubit.dart';
import 'package:camera_fall_demo/cubit/monitor_cubit.dart';

/// Wizard: pick a camera -> brand + password -> test -> done.
class CameraSetupScreen extends StatelessWidget {
  const CameraSetupScreen({super.key});

  /// Opens the wizard; returns true when a camera was connected.
  static Future<bool?> open(BuildContext context) {
    final api = context.read<MonitorCubit>().api;
    if (api == null) return Future.value(false);
    return Navigator.of(context).push<bool>(
      MaterialPageRoute(
        builder: (_) => BlocProvider(
          create: (_) => CameraSetupCubit(api)..start(),
          child: const CameraSetupScreen(),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return BlocBuilder<CameraSetupCubit, CameraSetupState>(
      builder: (context, state) {
        final (title, stepNo) = switch (state.step) {
          SetupStep.pick => ('Chọn camera', 1),
          SetupStep.credentials => ('Hãng và mật khẩu', 2),
          SetupStep.connecting => ('Đang kết nối', 3),
          SetupStep.done => ('Hoàn tất', 3),
        };
        return Scaffold(
          appBar: AppBar(title: Text('Thêm camera · Bước $stepNo/3: $title')),
          body: SafeArea(
            child: switch (state.step) {
              SetupStep.pick => _PickStep(state: state),
              SetupStep.credentials => _CredentialsStep(state: state),
              SetupStep.connecting => const _ConnectingStep(),
              SetupStep.done => _DoneStep(state: state),
            },
          ),
        );
      },
    );
  }
}

class _PickStep extends StatefulWidget {
  const _PickStep({required this.state});

  final CameraSetupState state;

  @override
  State<_PickStep> createState() => _PickStepState();
}

class _PickStepState extends State<_PickStep> {
  final _manual = TextEditingController();

  @override
  void dispose() {
    _manual.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = widget.state;
    final cubit = context.read<CameraSetupCubit>();
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        const Text(
          'Camera tìm thấy trong mạng của máy chạy server. Chọn một camera, '
          'hoặc nhập địa chỉ IP nếu không thấy.',
        ),
        const SizedBox(height: 12),
        if (state.scanning)
          const Row(
            children: [
              SizedBox(
                width: 18,
                height: 18,
                child: CircularProgressIndicator(strokeWidth: 2),
              ),
              SizedBox(width: 12),
              Text('Đang quét mạng…'),
            ],
          ),
        if (state.error != null)
          Text(state.error!, style: const TextStyle(color: Colors.red)),
        if (!state.scanning && state.discovered.isEmpty && state.error == null)
          const Text('Không thấy camera nào. Nhập IP thủ công bên dưới.'),
        for (final c in state.discovered)
          Card(
            child: ListTile(
              enabled: !c.connected,
              leading: Icon(
                c.connected ? Icons.check_circle : Icons.videocam_outlined,
                color: c.connected ? Colors.green : null,
              ),
              title: Text(c.ip),
              subtitle: Text(
                c.connected
                    ? '${c.brandName}\nĐã kết nối'
                    : '${c.brandName}\n${c.evidence}',
              ),
              isThreeLine: true,
              trailing: c.connected ? null : const Icon(Icons.chevron_right),
              onTap: c.connected
                  ? null
                  : () => cubit.selectHost(c.ip, brandId: c.brandId),
            ),
          ),
        const SizedBox(height: 8),
        OutlinedButton.icon(
          onPressed: state.scanning ? null : cubit.rescan,
          icon: const Icon(Icons.refresh),
          label: const Text('Quét lại'),
        ),
        const Divider(height: 32),
        TextField(
          controller: _manual,
          keyboardType: TextInputType.number,
          decoration: const InputDecoration(
            labelText: 'Hoặc nhập IP camera',
            hintText: '192.168.1.20',
            border: OutlineInputBorder(),
          ),
        ),
        const SizedBox(height: 8),
        FilledButton(
          onPressed: () {
            final ip = _manual.text.trim();
            if (ip.isNotEmpty) cubit.selectHost(ip);
          },
          child: const Text('Tiếp tục'),
        ),
      ],
    );
  }
}

class _CredentialsStep extends StatefulWidget {
  const _CredentialsStep({required this.state});

  final CameraSetupState state;

  @override
  State<_CredentialsStep> createState() => _CredentialsStepState();
}

class _CredentialsStepState extends State<_CredentialsStep> {
  final _password = TextEditingController();
  final _username = TextEditingController();
  final _port = TextEditingController();
  final _path = TextEditingController();
  bool _obscure = true;

  @override
  void dispose() {
    _password.dispose();
    _username.dispose();
    _port.dispose();
    _path.dispose();
    super.dispose();
  }

  String? _blankToNull(String s) => s.trim().isEmpty ? null : s.trim();

  void _submit() {
    context.read<CameraSetupCubit>().connect(
      password: _password.text,
      username: _blankToNull(_username.text),
      port: int.tryParse(_port.text.trim()),
      path: _blankToNull(_path.text),
    );
  }

  @override
  Widget build(BuildContext context) {
    final state = widget.state;
    final cubit = context.read<CameraSetupCubit>();
    final brand = state.brand;
    final needsUsername = brand != null && brand.username.isEmpty;
    final failure = state.result;
    final problem = state.error ?? failure?.message;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Text(
          'Camera ${state.host}',
          style: Theme.of(context).textTheme.titleMedium,
        ),
        const SizedBox(height: 12),
        const Text('Hãng camera'),
        const SizedBox(height: 6),
        Wrap(
          spacing: 8,
          runSpacing: 4,
          children: [
            for (final b in state.brands)
              ChoiceChip(
                label: Text(b.name),
                selected: b.id == state.brandId,
                onSelected: (_) => cubit.selectBrand(b.id),
              ),
          ],
        ),
        if (brand != null && !brand.verified)
          const Padding(
            padding: EdgeInsets.only(top: 6),
            child: Text(
              'Đường dẫn luồng của hãng này chưa được kiểm chứng trên camera thật.',
              style: TextStyle(fontSize: 12, color: Colors.black54),
            ),
          ),
        const SizedBox(height: 16),
        if (needsUsername) ...[
          TextField(
            controller: _username,
            decoration: const InputDecoration(
              labelText: 'Tài khoản camera',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
        ],
        TextField(
          controller: _password,
          obscureText: _obscure,
          autocorrect: false,
          enableSuggestions: false,
          decoration: InputDecoration(
            labelText: 'Mật khẩu camera',
            helperText: brand?.passwordHint,
            helperMaxLines: 5,
            border: const OutlineInputBorder(),
            suffixIcon: IconButton(
              icon: Icon(_obscure ? Icons.visibility : Icons.visibility_off),
              onPressed: () => setState(() => _obscure = !_obscure),
            ),
          ),
          onSubmitted: (_) => _submit(),
        ),
        ExpansionTile(
          tilePadding: EdgeInsets.zero,
          title: const Text('Nâng cao'),
          children: [
            if (!needsUsername)
              TextField(
                controller: _username,
                decoration: InputDecoration(
                  labelText: 'Tài khoản',
                  hintText: brand?.username,
                  border: const OutlineInputBorder(),
                ),
              ),
            const SizedBox(height: 8),
            TextField(
              controller: _port,
              keyboardType: TextInputType.number,
              decoration: InputDecoration(
                labelText: 'Cổng RTSP',
                hintText: '${brand?.port ?? 554}',
                border: const OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: _path,
              decoration: InputDecoration(
                labelText: 'Đường dẫn luồng',
                hintText: brand?.path,
                border: const OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 8),
          ],
        ),
        if (problem != null) ...[
          const SizedBox(height: 8),
          Text(problem, style: const TextStyle(color: Colors.red)),
        ],
        const SizedBox(height: 16),
        FilledButton(onPressed: _submit, child: const Text('Kết nối')),
        TextButton(
          onPressed: cubit.backToPick,
          child: const Text('Đổi camera'),
        ),
      ],
    );
  }
}

class _ConnectingStep extends StatelessWidget {
  const _ConnectingStep();

  @override
  Widget build(BuildContext context) {
    return const Center(
      child: Padding(
        padding: EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            CircularProgressIndicator(),
            SizedBox(height: 16),
            Text(
              'Đang đăng nhập camera và đọc hình…\nCó thể mất tới 15 giây.',
              textAlign: TextAlign.center,
            ),
          ],
        ),
      ),
    );
  }
}

class _DoneStep extends StatelessWidget {
  const _DoneStep({required this.state});

  final CameraSetupState state;

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Icon(Icons.check_circle, color: Colors.green, size: 72),
            const SizedBox(height: 12),
            Text(
              'Đã kết nối camera ${state.host}',
              style: Theme.of(context).textTheme.titleMedium,
              textAlign: TextAlign.center,
            ),
            const SizedBox(height: 4),
            const Text(
              'Server đang phân tích hình từ camera này.',
              textAlign: TextAlign.center,
            ),
            const SizedBox(height: 20),
            FilledButton(
              onPressed: () => Navigator.of(context).pop(true),
              child: const Text('Xem giám sát'),
            ),
          ],
        ),
      ),
    );
  }
}
