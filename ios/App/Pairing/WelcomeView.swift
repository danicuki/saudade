import SaudadeCore
import SwiftUI

/// The first screen: how to connect this phone to the computer where Saudade lives.
struct WelcomeView: View {
    @Environment(Session.self) private var session
    @State private var isScanning = false
    /// What the camera read, used when its sheet is gone: two sheets cannot be up at once.
    @State private var scanned: String?
    @State private var link: PairingLink?
    @State private var problem: PairingLink.Problem?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 24) {
                    VStack(spacing: 12) {
                        Rings().frame(width: 76, height: 76)
                        Text(verbatim: "Saudade").font(.largeTitle.weight(.semibold)).bookish()
                        Text("The people of your life, from your own computer.")
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                    }
                    .padding(.top, 24)
                    if session.wasRemoved {
                        Label("This iPhone was removed on your computer. Pair it again to go on.", systemImage: "iphone.slash")
                            .font(.subheadline)
                            .padding()
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(.orange.opacity(0.15), in: .rect(cornerRadius: 14))
                    }
                    VStack(alignment: .leading, spacing: 18) {
                        step(1, "On your computer, open Saudade and go to **Preferences > iPhone**.")
                        step(2, "Turn it on and choose **Add an iPhone**. A code appears.")
                        step(3, "Scan the code here. Both must be on the same network.")
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.horizontal, 24)
                .frame(maxWidth: 560)
                .frame(maxWidth: .infinity)
            }
            .background(Color.paper)
            .safeAreaInset(edge: .bottom) { buttons }
            .sheet(isPresented: $isScanning, onDismiss: { take(scanned) }) {
                ScanSheet { text in
                    scanned = text
                    isScanning = false
                }
            }
            .sheet(item: $link) { PairingSheet(link: $0) }
            .alert("This code cannot be used", isPresented: Binding(has: $problem), presenting: problem) { _ in
                Button("OK") {}
            } message: { problem in
                Text(verbatim: problem.words)
            }
        }
    }

    private func step(_ number: Int, _ text: LocalizedStringKey) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 14) {
            Text(verbatim: number.formatted())
                .font(.headline)
                .foregroundStyle(.tint)
                .frame(minWidth: 20)
            Text(text)
        }
        .accessibilityElement(children: .combine)
    }

    private var buttons: some View {
        VStack(spacing: 12) {
            Button {
                isScanning = true
            } label: {
                Label("Scan the code", systemImage: "qrcode.viewfinder").frame(maxWidth: .infinity)
            }
            .prominent()
            .controlSize(.large)
            HStack {
                // The system's own button: it reads what was copied without asking for permission.
                PasteButton(payloadType: String.self) { texts in
                    Task { @MainActor in take(texts.first) }
                }
                .labelStyle(.titleAndIcon)
                .accessibilityHint("Pastes the pairing link copied from your computer.")
                Spacer()
                Button("See it with examples") { session.showExamples() }
                    .accessibilityIdentifier("examples")
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 12)
        .frame(maxWidth: 560)
        .frame(maxWidth: .infinity)
        .background(.bar)
    }

    private func take(_ text: String?) {
        guard let text else { return }
        scanned = nil
        do { link = try PairingLink(text) } catch { problem = error }
    }
}

extension PairingLink.Problem {
    var words: String {
        switch self {
        case .notSaudade: String(localized: "It is not a code of Saudade. On your computer, open Preferences > iPhone and choose Add an iPhone.")
        case .newer: String(localized: "It was made by a newer Saudade. Install the new version of this app.")
        case .damaged: String(localized: "Part of it is missing. Ask your computer for a new one.")
        case .notPrivate: String(localized: "It points to the public internet, where Saudade never is. Do not trust it.")
        }
    }
}
