import 'package:flutter_test/flutter_test.dart';

import 'package:camera_fall_demo/main.dart';

void main() {
  testWidgets('starts on the connect screen', (tester) async {
    await tester.pumpWidget(const DemoApp());

    expect(find.text('Kết nối tới server AI'), findsOneWidget);
    expect(find.text('Kết nối'), findsOneWidget);
  });
}
