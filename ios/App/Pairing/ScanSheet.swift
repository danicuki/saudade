import AVFoundation
import SwiftUI
import UIKit
import VisionKit

/// The camera, looking for the code on the computer's screen. The picture is read on the phone and
/// never kept.
struct ScanSheet: View {
    let found: @MainActor (String) -> Void

    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @State private var stage = Stage.asking

    enum Stage { case asking, ready, denied, noCamera }

    var body: some View {
        NavigationStack {
            Group {
                switch stage {
                case .asking:
                    ProgressView()
                case .ready:
                    Scanner(found: found)
                        .ignoresSafeArea(edges: .bottom)
                        .overlay(alignment: .bottom) {
                            Text("Point at the code on your computer's screen.")
                                .font(.subheadline)
                                .padding(.horizontal, 16)
                                .padding(.vertical, 10)
                                .background(.regularMaterial, in: .capsule)
                                .padding(.bottom, 32)
                        }
                case .denied:
                    ContentUnavailableView {
                        Label("No access to the camera", systemImage: "camera.fill")
                    } description: {
                        Text("Allow the camera in Settings, or copy the link on your computer and paste it here.")
                    } actions: {
                        Button("Open Settings") {
                            if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                        }
                        .prominent()
                    }
                case .noCamera:
                    ContentUnavailableView {
                        Label("The camera cannot be used", systemImage: "camera.fill")
                    } description: {
                        Text("Copy the link on your computer and paste it here.")
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .navigationTitle("Scan the code")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
            }
        }
        .task {
            guard DataScannerViewController.isSupported else {
                stage = .noCamera
                return
            }
            let allowed = await AVCaptureDevice.requestAccess(for: .video)
            stage = !allowed ? .denied : DataScannerViewController.isAvailable ? .ready : .noCamera
        }
    }
}

private struct Scanner: UIViewControllerRepresentable {
    let found: @MainActor (String) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(found: found) }

    func makeUIViewController(context: Context) -> DataScannerViewController {
        let scanner = DataScannerViewController(recognizedDataTypes: [.barcode(symbologies: [.qr])], isHighlightingEnabled: true)
        scanner.delegate = context.coordinator
        return scanner
    }

    func updateUIViewController(_ scanner: DataScannerViewController, context: Context) {
        if !scanner.isScanning { try? scanner.startScanning() }
    }

    static func dismantleUIViewController(_ scanner: DataScannerViewController, coordinator: Coordinator) {
        scanner.stopScanning()
    }

    @MainActor final class Coordinator: NSObject, DataScannerViewControllerDelegate {
        private let found: @MainActor (String) -> Void
        private var isDone = false

        init(found: @escaping @MainActor (String) -> Void) { self.found = found }

        func dataScanner(_ dataScanner: DataScannerViewController, didAdd addedItems: [RecognizedItem], allItems: [RecognizedItem]) {
            for case .barcode(let code) in addedItems {
                guard !isDone, let text = code.payloadStringValue else { continue }
                isDone = true
                found(text)
            }
        }
    }
}
