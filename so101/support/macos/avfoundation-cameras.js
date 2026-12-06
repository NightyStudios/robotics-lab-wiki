ObjC.import('Foundation');
ObjC.import('AVFoundation');

function avConstant(name) {
    try {
        return ObjC.unwrap($[name]) || null;
    } catch (_) {
        return null;
    }
}

function cameras(devices) {
    var found = [];
    for (var i = 0; i < Number(devices.count); i++) {
        var device = devices.objectAtIndex(i);
        found.push({
            name: ObjC.unwrap(device.localizedName),
            uid: ObjC.unwrap(device.uniqueID),
            type: ObjC.unwrap(device.deviceType)
        });
    }
    return found;
}

function discover(types, media) {
    var deviceTypes = $.NSMutableArray.array;
    types.filter(Boolean).forEach(function (name) {
        deviceTypes.addObject($(name));
    });
    if (!Number(deviceTypes.count)) {
        return [];
    }
    var session = $.AVCaptureDeviceDiscoverySession
        .discoverySessionWithDeviceTypesMediaTypePosition(deviceTypes, $(media), 0);
    return cameras(session.devices);
}

function run() {
    var video = avConstant('AVMediaTypeVideo') || 'vide';
    var muxed = avConstant('AVMediaTypeMuxed') || 'muxx';
    var layouts = [];
    try {
        var external = avConstant('AVCaptureDeviceTypeExternal') ||
            avConstant('AVCaptureDeviceTypeExternalUnknown');
        var continuity = avConstant('AVCaptureDeviceTypeContinuityCamera');
        var devices = discover([
            avConstant('AVCaptureDeviceTypeBuiltInWideAngleCamera') ||
                'AVCaptureDeviceTypeBuiltInWideAngleCamera',
            avConstant('AVCaptureDeviceTypeDeskViewCamera'),
            continuity,
            external
        ], video);
        var mux = discover([external], muxed);
        layouts.push(devices.concat(mux));
        if (continuity) {
            layouts.push(devices.filter(function (device) {
                return device.type !== continuity;
            }).concat(mux));
        }
    } catch (_) {
        // The older discovery API is also used by some FFmpeg builds.
    }
    try {
        layouts.push(cameras($.AVCaptureDevice.devicesWithMediaType($(video)))
            .concat(cameras($.AVCaptureDevice.devicesWithMediaType($(muxed)))));
    } catch (_) {
        // Current builds can still use the AVFoundation discovery session.
    }
    return JSON.stringify(layouts);
}
