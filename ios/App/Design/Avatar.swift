import SaudadeCore
import SwiftUI
import UIKit

/// The photos asked for so far, in memory only.
@MainActor
final class Photos {
    private let kept = NSCache<NSString, UIImage>()
    private let api: API

    init(api: API) {
        self.api = api
        kept.countLimit = 400
    }

    func kept(_ uid: String) -> UIImage? { kept.object(forKey: uid as NSString) }

    func load(_ uid: String, side: CGFloat) async -> UIImage? {
        if let here = kept(uid) { return here }
        guard let data = try? await api.photo(uid), let image = UIImage(data: data) else { return nil }
        // Decoded away from the main thread, no larger than it is ever shown.
        let small = await image.byPreparingThumbnail(ofSize: Self.fill(image.size, side: side)) ?? image
        kept.setObject(small, forKey: uid as NSString)
        return small
    }

    /// The size that covers a square of `side` without changing the shape of the picture.
    private static func fill(_ size: CGSize, side: CGFloat) -> CGSize {
        let short = min(size.width, size.height)
        guard short > side else { return size }
        return CGSize(width: size.width * side / short, height: size.height * side / short)
    }
}

extension EnvironmentValues {
    private struct PhotosKey: EnvironmentKey { static let defaultValue: Photos? = nil }

    var photos: Photos? {
        get { self[PhotosKey.self] }
        set { self[PhotosKey.self] = newValue }
    }
}

/// A person's photo or initials, in a ring of the colour of their closeness.
struct Avatar: View {
    let uid: String
    let name: String
    let band: Band
    let hasPhoto: Bool
    var side: CGFloat = 44

    @Environment(\.photos) private var photos
    @State private var image: UIImage?

    var body: some View {
        ZStack {
            if let image = image ?? photos?.kept(uid) {
                Image(uiImage: image)
                    .resizable()
                    .scaledToFill()
            } else {
                band.color.opacity(0.16)
                Text(verbatim: initials)
                    .font(.system(size: side * 0.36, weight: .semibold, design: .serif))
                    .foregroundStyle(band.color)
            }
        }
        .frame(width: side, height: side)
        .clipShape(.circle)
        .padding(3)
        .overlay { Circle().strokeBorder(band.color, lineWidth: band == .none ? 1 : 2) }
        .accessibilityHidden(true)   // the line beside it says the name and the closeness
        .task(id: uid) {
            image = nil
            if hasPhoto { image = await photos?.load(uid, side: 96 * 3) }
        }
    }

    private var initials: String {
        let words = name.split { !$0.isLetter }
        let letters = [words.first?.first, words.count > 1 ? words.last?.first : nil].compactMap { $0 }
        return letters.isEmpty ? "?" : String(letters).localizedUppercase
    }
}
