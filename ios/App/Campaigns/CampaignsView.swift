import SaudadeCore
import SwiftUI

/// Everything the owner showed to people, or is about to.
struct CampaignsView: View {
    let api: API
    @State private var page = Loader<CampaignsPage>()
    @State private var beginning: CampaignKind?
    @State private var opened: CreatedCampaign?
    @State private var makesFile = false

    var body: some View {
        Loaded(loader: page, retry: load) { found in
            if found.items.isEmpty { empty } else { list(found) }
        }
        .navigationTitle("Campaigns")
        .toolbar { ToolbarItem(placement: .topBarTrailing) { new } }
        .sheet(item: $beginning) { kind in
            NewCampaignSheet(api: api, kind: kind) { opened = $0 }
        }
        .sheet(isPresented: $makesFile) { NewsletterSheet(api: api, campaign: nil) }
        .navigationDestination(item: $opened) { CampaignView(id: $0.id, api: api) }
        .task { await load() }
        .accessibilityIdentifier("campaigns")
    }

    private var new: some View {
        Menu("New campaign", systemImage: "plus") {
            Button("Show something I made", systemImage: "square.and.arrow.up") { beginning = .article }
            Button("Reconnect with people", systemImage: "heart") { beginning = .reconnect }
        }
        .accessibilityIdentifier("new-campaign")
    }

    private var empty: some View {
        ContentUnavailableView {
            Label("No campaign yet", systemImage: "paperplane")
        } description: {
            Text("Show a text, a video or a book of yours to the right people, or write to the ones who went far. One personal message at a time: nothing is sent by itself.")
        } actions: {
            Button("Show something I made") { beginning = .article }.prominent()
            Button("Reconnect with people") { beginning = .reconnect }
        }
    }

    private func list(_ found: CampaignsPage) -> some View {
        List {
            if let failure = page.failure { StaleRow(failure: failure, retry: load) }
            Section {
                ForEach(found.items) { item in
                    NavigationLink(value: Route.campaign(item.id)) { CampaignRow(item: item) }.accessibilityIdentifier("campaign-row")
                }
            } footer: {
                if let pace = found.pace { PaceNote(pace: pace) }
            }
            if found.accepted > 0 {
                Section {
                    Button("File for the newsletter", systemImage: "doc.badge.arrow.up") { makesFile = true }
                } footer: {
                    Text("\(found.accepted) people said yes to the newsletter. Only their emails go into the file.")
                }
            }
        }
        .onPaper()
        .pullToRefresh(load)
    }

    private func load() async { await page.load { [api] in try await api.campaigns() } }
}

struct CampaignRow: View {
    let item: CampaignsPage.Item

    var body: some View {
        let sent = item.count(where: \.isDone)
        let answered = item.count { $0 == .answered || $0 == .accepted }
        VStack(alignment: .leading, spacing: 6) {
            Text(verbatim: "\(Words.campaign(item.kind)) · \(Words.day(item.created))").font(.footnote).foregroundStyle(.secondary)
            Text(verbatim: item.title).font(.headline).bookish()
            ProgressView(value: Double(sent), total: Double(max(1, item.count, sent))).accessibilityHidden(true)
            Flow(spacing: 12) {
                Text("\(item.count) people")
                Text("\(sent) sent")
                if answered > 0 { Text("\(answered) answered") }
                if item.drafts > 0, sent < item.count { Text("\(item.drafts) messages written") }
            }
            .font(.subheadline)
            .foregroundStyle(.secondary)
        }
        .padding(.vertical, 2)
        .accessibilityElement(children: .combine)
    }
}

/// The emails of who said yes, handed to the person as a file. It is never written on the phone.
struct NewsletterSheet: View {
    let api: API
    /// Nil: all the campaigns.
    let campaign: Int?
    @State private var file = Loader<NewsletterFile>()
    @Environment(Session.self) private var session

    var body: some View {
        NavigationStack {
            Loaded(loader: file, retry: load) { found in
                List {
                    Section {
                        if found.count > 0 {
                            ShareLink(item: NewsletterTable(file: found), preview: SharePreview(found.name, image: Image(systemName: "tablecells"))) {
                                Label("Share the file", systemImage: "square.and.arrow.up")
                            }
                        } else {
                            Text("Nobody with an email address said yes yet.").foregroundStyle(.secondary)
                        }
                    } footer: {
                        if found.count > 0 { Text("\(found.count) emails, only of people who said yes. Import it in your newsletter.") }
                    }
                    if !found.skipped.isEmpty {
                        Section("Said yes, but left out") {
                            ForEach(found.skipped, id: \.uid) { one in
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(verbatim: Words.name(one.name)).font(.headline).bookish()
                                    if let reason = one.reason { Text(verbatim: session.text(reason)).font(.subheadline).foregroundStyle(.secondary) }
                                }
                            }
                        }
                    }
                }
                .onPaper()
            }
            .navigationTitle("File for the newsletter")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { DoneButton() } }
        }
        .presentationDetents([.medium, .large])
        .task { await load() }
    }

    private func load() async { await file.load { [api, campaign] in try await api.newsletterFile(campaign) } }
}

private struct NewsletterTable: Transferable {
    let file: NewsletterFile

    static var transferRepresentation: some TransferRepresentation {
        DataRepresentation(exportedContentType: .commaSeparatedText) { Data($0.file.text.utf8) }.suggestedFileName("newsletter.csv")
    }
}
