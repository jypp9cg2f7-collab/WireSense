import AppKit

private typealias NavigationCallback = @convention(c) (Int32) -> Void

private final class WorkspaceSidebar: NSView {
    private let accent = NSColor(srgbRed: 0.03, green: 0.32, blue: 0.70, alpha: 1)
    private let selection = NSColor(srgbRed: 0.84, green: 0.91, blue: 0.99, alpha: 1)
    private let modeLabel = NSTextField(labelWithString: "")
    private let onNavigate: NavigationCallback
    private var buttons: [NSButton] = []
    private var selectedIndex = 0

    init(onNavigate: @escaping NavigationCallback) {
        self.onNavigate = onNavigate
        super.init(frame: .zero)
        setAccessibilityRole(.group)
        setAccessibilityLabel("WireSense sidebar")

        if #available(macOS 26.0, *), !NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency {
            let glass = NSGlassEffectView()
            glass.cornerRadius = 16
            glass.style = .regular
            installInsetView(glass)
        } else if !NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency {
            let material = NSVisualEffectView()
            material.material = .sidebar
            material.blendingMode = .withinWindow
            material.state = .active
            material.wantsLayer = true
            material.layer?.cornerRadius = 16
            material.layer?.masksToBounds = true
            installInsetView(material)
        } else {
            let material = NSView()
            material.wantsLayer = true
            material.layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
            material.layer?.cornerRadius = 16
            installInsetView(material)
        }
        let content = NSView()
        installInsetView(content)

        let mark = NSImageView(image: symbol("waveform.path", size: 16) ?? NSImage(size: .zero))
        mark.contentTintColor = .white
        let markBackground = NSView()
        markBackground.wantsLayer = true
        markBackground.layer?.backgroundColor = accent.cgColor
        markBackground.layer?.cornerRadius = 9
        mark.translatesAutoresizingMaskIntoConstraints = false
        markBackground.addSubview(mark)

        let identity = NSStackView(views: [markBackground, label("WireSense", size: 17, weight: .semibold)])
        identity.alignment = .centerY
        identity.spacing = 9

        let navigation = NSStackView()
        navigation.orientation = .vertical
        navigation.alignment = .leading
        navigation.spacing = 4

        let items = [
            ("Overview", "rectangle.grid.2x2"),
            ("Analyze", "waveform.path.ecg"),
            ("History", "clock.arrow.circlepath"),
            ("Live Capture", "antenna.radiowaves.left.and.right"),
            ("Models", "cpu"),
            ("Training", "slider.horizontal.3"),
            ("Settings", "gearshape"),
        ]
        for (index, item) in items.enumerated() {
            if index == 0 || index == 4 {
                let heading = label(index == 0 ? "Workspace" : "Configuration", size: 11, weight: .semibold)
                heading.textColor = .secondaryLabelColor
                let group = NSView()
                heading.translatesAutoresizingMaskIntoConstraints = false
                group.addSubview(heading)
                NSLayoutConstraint.activate([
                    heading.leadingAnchor.constraint(equalTo: group.leadingAnchor, constant: 8),
                    heading.trailingAnchor.constraint(lessThanOrEqualTo: group.trailingAnchor),
                    heading.bottomAnchor.constraint(equalTo: group.bottomAnchor, constant: -4),
                    group.heightAnchor.constraint(equalToConstant: index == 0 ? 22 : 36),
                ])
                navigation.addArrangedSubview(group)
                group.widthAnchor.constraint(equalTo: navigation.widthAnchor).isActive = true
            }
            let button = NSButton(title: item.0, image: symbol(item.1) ?? NSImage(size: .zero),
                                  target: self, action: #selector(navigate(_:)))
            button.isBordered = false
            button.alignment = .left
            button.imagePosition = .imageLeading
            button.focusRingType = .default
            button.tag = index
            let row = NSView()
            row.wantsLayer = true
            row.layer?.cornerRadius = 8
            row.addSubview(button)
            button.translatesAutoresizingMaskIntoConstraints = false
            navigation.addArrangedSubview(row)
            NSLayoutConstraint.activate([
                row.widthAnchor.constraint(equalTo: navigation.widthAnchor),
                row.heightAnchor.constraint(equalToConstant: 34),
                button.leadingAnchor.constraint(equalTo: row.leadingAnchor, constant: 8),
                button.trailingAnchor.constraint(equalTo: row.trailingAnchor, constant: -6),
                button.topAnchor.constraint(equalTo: row.topAnchor),
                button.bottomAnchor.constraint(equalTo: row.bottomAnchor),
            ])
            buttons.append(button)
            styleButton(button, selected: index == selectedIndex)
        }

        let modeTitle = label("Analysis mode", size: 11, weight: .medium)
        modeTitle.textColor = .secondaryLabelColor
        modeLabel.font = .systemFont(ofSize: 12, weight: .semibold)
        let mode = NSStackView(views: [modeTitle, modeLabel])
        mode.orientation = .vertical
        mode.alignment = .leading
        mode.spacing = 3

        for view in [identity, navigation, mode] {
            view.translatesAutoresizingMaskIntoConstraints = false
            content.addSubview(view)
        }
        NSLayoutConstraint.activate([
            markBackground.widthAnchor.constraint(equalToConstant: 31),
            markBackground.heightAnchor.constraint(equalToConstant: 31),
            mark.centerXAnchor.constraint(equalTo: markBackground.centerXAnchor),
            mark.centerYAnchor.constraint(equalTo: markBackground.centerYAnchor),
            identity.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 15),
            identity.topAnchor.constraint(equalTo: content.topAnchor, constant: 18),
            navigation.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 10),
            navigation.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -10),
            navigation.topAnchor.constraint(equalTo: identity.bottomAnchor, constant: 20),
            mode.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 18),
            mode.trailingAnchor.constraint(lessThanOrEqualTo: content.trailingAnchor, constant: -14),
            mode.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -18),
        ])
    }

    required init?(coder: NSCoder) { nil }

    private func installInsetView(_ view: NSView) {
        addSubview(view)
        view.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            view.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            view.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -6),
            view.topAnchor.constraint(equalTo: topAnchor, constant: 8),
            view.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -10),
        ])
    }

    private func label(_ title: String, size: CGFloat, weight: NSFont.Weight) -> NSTextField {
        let field = NSTextField(labelWithString: title)
        field.font = .systemFont(ofSize: size, weight: weight)
        return field
    }

    private func symbol(_ name: String, size: CGFloat = 14) -> NSImage? {
        NSImage(systemSymbolName: name, accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: size, weight: .medium))
    }

    private func styleButton(_ button: NSButton, selected: Bool) {
        button.superview?.layer?.backgroundColor = selected ? selection.cgColor : NSColor.clear.cgColor
        button.contentTintColor = selected ? accent : .secondaryLabelColor
        button.attributedTitle = NSAttributedString(string: button.title, attributes: [
            .font: NSFont.systemFont(ofSize: 13, weight: selected ? .semibold : .medium),
            .foregroundColor: selected ? accent : NSColor.labelColor,
        ])
        button.setAccessibilityValue(selected ? "Selected" : "")
    }

    func update(index: Int, mode: String) {
        if buttons.indices.contains(index), index != selectedIndex {
            styleButton(buttons[selectedIndex], selected: false)
            selectedIndex = index
            styleButton(buttons[selectedIndex], selected: true)
        }
        modeLabel.stringValue = mode
    }

    @objc private func navigate(_ sender: NSButton) {
        onNavigate(Int32(sender.tag))
    }
}

@_cdecl("wiresense_install_sidebar")
public func installSidebar(_ callback: @convention(c) (Int32) -> Void,
                           _ width: Int32) -> UnsafeMutableRawPointer? {
    guard let window = NSApp.windows.first(where: { $0.title == "WireSense" && $0.isVisible }),
          let host = window.contentView else { return nil }
    window.appearance = NSAppearance(named: .aqua)
    let sidebar = WorkspaceSidebar(onNavigate: callback)
    sidebar.frame = NSRect(x: 0, y: 0, width: CGFloat(width), height: host.bounds.height)
    sidebar.autoresizingMask = [.height]
    host.addSubview(sidebar, positioned: .above, relativeTo: nil)
    return Unmanaged.passUnretained(sidebar).toOpaque()
}

@_cdecl("wiresense_update_sidebar")
public func updateSidebar(_ handle: UnsafeMutableRawPointer, _ index: Int32, _ mode: UnsafePointer<CChar>) {
    let sidebar = Unmanaged<WorkspaceSidebar>.fromOpaque(handle).takeUnretainedValue()
    sidebar.update(index: Int(index), mode: String(cString: mode))
}
