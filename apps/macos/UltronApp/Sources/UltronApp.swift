import AppKit
import SwiftUI

@main
struct UltronApp: App {
    @StateObject private var backend = BackendManager()

    var body: some Scene {
        WindowGroup("Ultron") {
            RootView()
                .environmentObject(backend)
                .frame(minWidth: 1100, minHeight: 700)
        }
        .defaultSize(width: 1280, height: 800)
        .commands {
            CommandGroup(replacing: .newItem) {}
            CommandMenu("Ultron") {
                Button("Restart Backend") {
                    backend.restart()
                }
                Divider()
                Button("Quit Ultron") {
                    NSApp.terminate(nil)
                }
                .keyboardShortcut("q", modifiers: [.command])
            }
        }
    }
}

struct RootView: View {
    @EnvironmentObject private var backend: BackendManager

    var body: some View {
        ZStack {
            Color(red: 0.02, green: 0.02, blue: 0.03)
                .ignoresSafeArea()

            if let url = backend.url {
                WebViewContainer(url: url)
                    .ignoresSafeArea()
            } else if let error = backend.errorMessage {
                VStack(spacing: 14) {
                    Text("Ultron")
                        .font(.system(size: 28, weight: .bold))
                        .foregroundStyle(.white)
                    Text(error)
                        .font(.system(size: 13))
                        .foregroundStyle(.orange)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: 560)
                    Button("Retry") {
                        backend.restart()
                    }
                    .buttonStyle(.borderedProminent)
                }
                .padding(32)
            } else {
                VStack(spacing: 14) {
                    ProgressView()
                    Text(backend.status)
                        .font(.system(size: 13))
                        .foregroundStyle(.white.opacity(0.75))
                }
            }
        }
        .onAppear {
            backend.start()
        }
    }
}
