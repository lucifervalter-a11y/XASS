import Foundation
import IOKit.ps

struct Metrics: Encodable {
    var battery_percent: Int?
    var thermal_state: String?

    static func sample(battery: Bool, thermal: Bool) -> Self {
        var result = Metrics()
        if battery { result.battery_percent = internalBatteryPercent() }
        if thermal {
            switch ProcessInfo.processInfo.thermalState {
            case .nominal: result.thermal_state = "nominal"
            case .fair: result.thermal_state = "fair"
            case .serious: result.thermal_state = "serious"
            case .critical: result.thermal_state = "critical"
            @unknown default: break
            }
        }
        return result
    }

    private static func internalBatteryPercent() -> Int? {
        guard let info = IOPSCopyPowerSourcesInfo()?.takeRetainedValue(),
              let sources = IOPSCopyPowerSourcesList(info)?.takeRetainedValue() as? [CFTypeRef]
        else { return nil }
        for source in sources {
            guard let data = IOPSGetPowerSourceDescription(info, source)?.takeUnretainedValue() as? [String: Any],
                  data[kIOPSTypeKey] as? String == kIOPSInternalBatteryType,
                  let current = data[kIOPSCurrentCapacityKey] as? Int,
                  let maximum = data[kIOPSMaxCapacityKey] as? Int,
                  maximum > 0, (0...maximum).contains(current) else { continue }
            return Int((100 * Double(current) / Double(maximum)).rounded())
        }
        return nil
    }
}