// A small app to try ios-session-ctl on: greet someone, look at Settings (with a guarded Erase data), attach a picture
// from the photo library and a file, such as a PDF, from the Files picker. Every control has an accessibility
// identifier, which the plugin in ../automation uses.

import os
import PhotosUI
import SwiftUI
import UniformTypeIdentifiers
#if DEBUG
import ISCProbe
#endif

let log = Logger(subsystem: "ios-session-ctl.sample", category: "SAMPLE")

@main
struct SampleApp: App {
    @StateObject private var model = Model.shared

    init() {
        #if DEBUG
        // The probe copies the log for `ios-session-ctl logs` on an iPhone. The handlers are this app's own: its
        // plugin, ../automation/sample.py, calls them with asc.probe_call.
        ISCProbe.start()
        let model = Model.shared
        ISCProbe.handle("model") { _ in
            ["greetCount": model.greetCount, "lastName": model.lastName]
        }
        ISCProbe.handle("set-greet-count") { arguments in
            guard let count = arguments["count"] as? Int, count >= 0 else {
                throw ISCProbeError("count: give a whole number, 0 or more")
            }
            model.greetCount = count
            return count
        }
        #endif
    }

    var body: some Scene {
        WindowGroup {
            NavigationStack {
                HomeView()
            }
            .environmentObject(model)
        }
    }
}

@MainActor
final class Model: ObservableObject {
    static let shared = Model()

    @AppStorage("greetCount") var greetCount = 0
    @AppStorage("lastName") var lastName = ""
}

struct HomeView: View {
    @EnvironmentObject var model: Model
    @State private var name = ""
    @State private var greeting = ""

    var body: some View {
        Form {
            Section("Greet") {
                TextField("Your name", text: $name)
                    .accessibilityIdentifier("name_input")
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Greet") {
                    greeting = "Hello, \(name)!"
                    model.greetCount += 1
                    model.lastName = name
                    log.info("greeted \(name, privacy: .public)")
                    print("greet pressed, count \(model.greetCount)")
                    #if DEBUG
                    ISCProbe.set("greeting", greeting)
                    #endif
                }
                .accessibilityIdentifier("greet_button")
                .disabled(name.isEmpty)
                if !greeting.isEmpty {
                    Text(greeting).accessibilityIdentifier("greeting_text")
                }
            }
            Section {
                NavigationLink("Attachments") { AttachmentsView() }
                    .accessibilityIdentifier("attachments_button")
                NavigationLink("Settings") { SettingsView() }
                    .accessibilityIdentifier("settings_button")
            }
        }
        .navigationTitle("Sample Home")
    }
}

struct SettingsView: View {
    @EnvironmentObject var model: Model
    @State private var confirming = false

    var body: some View {
        Form {
            Text("Greetings: \(model.greetCount)").accessibilityIdentifier("greet_count_text")
            Button("Erase data", role: .destructive) { confirming = true }
                .accessibilityIdentifier("erase_button")
        }
        .navigationTitle("Settings")
        .confirmationDialog("Erase all saved data?", isPresented: $confirming, titleVisibility: .visible) {
            Button("Erase", role: .destructive) {
                model.greetCount = 0
                model.lastName = ""
                log.info("erased")
            }
            .accessibilityIdentifier("erase_confirm_button")
        }
    }
}

struct AttachmentsView: View {
    @State private var photo: PhotosPickerItem?
    @State private var imageText = "No picture"
    @State private var fileText = "No file"
    @State private var importing = false

    var body: some View {
        Form {
            Section("Picture") {
                PhotosPicker("Attach picture", selection: $photo, matching: .images)
                    .accessibilityIdentifier("attach_image_button")
                Text(imageText).accessibilityIdentifier("image_text")
            }
            Section("File") {
                Button("Attach file") { importing = true }
                    .accessibilityIdentifier("attach_file_button")
                Text(fileText).accessibilityIdentifier("file_text")
            }
        }
        .navigationTitle("Attachments")
        .onChange(of: photo) { _, item in
            guard let item else { return }
            Task {
                guard let data = try? await item.loadTransferable(type: Data.self), let image = UIImage(data: data) else {
                    imageText = "Could not read the picture"
                    return
                }
                imageText = "Picture \(Int(image.size.width * image.scale))x\(Int(image.size.height * image.scale)), \(data.count) bytes"
                log.info("attached picture \(data.count) bytes")
            }
        }
        .fileImporter(isPresented: $importing, allowedContentTypes: [.pdf, .data]) { result in
            switch result {
            case .success(let url):
                let access = url.startAccessingSecurityScopedResource()
                defer { if access { url.stopAccessingSecurityScopedResource() } }
                let size = (try? Data(contentsOf: url).count) ?? -1
                fileText = "\(url.lastPathComponent), \(size) bytes"
                log.info("attached file \(url.lastPathComponent, privacy: .public)")
            case .failure(let error):
                fileText = "Failed: \(error.localizedDescription)"
            }
        }
    }
}
