#import "ExchangeVideo.h"
#import <WebRTC/WebRTC.h>
#import <ReplayKit/ReplayKit.h>
#import <ImageIO/ImageIO.h>
#import <CoreMedia/CoreMedia.h>

static RTCPeerConnectionFactory *VideoFactory(void) {
    static RTCPeerConnectionFactory *factory;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        RTCSetMinDebugLogLevel(RTCLoggingSeverityNone);
        if (!RTCInitializeSSL()) return;
        RTCAudioSession.sharedInstance.useManualAudio = YES;
        RTCAudioSession.sharedInstance.isAudioEnabled = NO;
        factory = [[RTCPeerConnectionFactory alloc] initWithEncoderFactory:[RTCDefaultVideoEncoderFactory new]
                                                            decoderFactory:[RTCDefaultVideoDecoderFactory new]];
    });
    return factory;
}

// ReplayKit is process-wide. Keep the token until stop's completion, even
// when the initiating view has gone away before the consent reply.
static NSObject *captureOwner;

static void stopOwnedCapture(NSObject *token) {
    if (!token || token != captureOwner) return;
    [RPScreenRecorder.sharedRecorder stopCaptureWithHandler:^(NSError *error) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (captureOwner == token) captureOwner = nil;
        });
    }];
}

@interface XASSExchangeVideo () <RTCPeerConnectionDelegate, RPScreenRecorderDelegate>
@property(nonatomic, strong) NSObject *captureToken;
@property(nonatomic, strong) RTCPeerConnection *peer;
@property(nonatomic, strong) RTCMTLVideoView *renderer;
@property(nonatomic, strong) RTCVideoTrack *incoming;
@property(nonatomic, strong) RTCVideoTrack *outgoing;
@property(nonatomic, strong) RTCVideoCapturer *capture;
@property(nonatomic, strong) RTCVideoSource *source;
@property(nonatomic) BOOL presenting;
@property(nonatomic) BOOL gathering;
@property(nonatomic) BOOL stopped;
@property(nonatomic) BOOL capturing;
@property(nonatomic) BOOL recording;
@property(atomic) BOOL allowFrames;
@end

@implementation XASSExchangeVideo

- (UIView *)surface {
    if (!_renderer) {
        _renderer = [[RTCMTLVideoView alloc] initWithFrame:CGRectZero];
        _renderer.videoContentMode = UIViewContentModeScaleAspectFit;
        _renderer.backgroundColor = UIColor.blackColor;
    }
    return _renderer;
}

- (void)fail {
    if (self.stopped) return;
    if (self.stateChanged) self.stateChanged(@"failed");
    [self stop];
}

- (RTCMediaConstraints *)constraints {
    return [[RTCMediaConstraints alloc] initWithMandatoryConstraints:nil optionalConstraints:nil];
}

- (BOOL)openPeer {
    if (self.stopped || self.peer) return NO;
    RTCConfiguration *config = [RTCConfiguration new];
    config.iceServers = @[];
    config.sdpSemantics = RTCSdpSemanticsUnifiedPlan;
    config.tcpCandidatePolicy = RTCTcpCandidatePolicyDisabled;
    self.peer = [VideoFactory() peerConnectionWithConfiguration:config constraints:self.constraints delegate:self];
    if (!self.peer) { [self fail]; return NO; }
    NSNotificationCenter *events = NSNotificationCenter.defaultCenter;
    [events addObserver:self selector:@selector(leavingForeground:) name:UIApplicationWillResignActiveNotification object:nil];
    [events addObserver:self selector:@selector(leavingForeground:) name:UIApplicationDidEnterBackgroundNotification object:nil];
    return self.peer != nil;
}

- (void)leavingForeground:(NSNotification *)note {
    // Latch closed immediately, before the next SwiftUI layout / scene update.
    if (!self.allowFrames && [note.name isEqualToString:UIApplicationWillResignActiveNotification]
        && self.capturing) return;
    self.allowFrames = NO;
    [self fail];
}

- (void)screenRecorder:(RPScreenRecorder *)recorder
  didStopRecordingWithPreviewViewController:(RPPreviewViewController *)preview
  error:(NSError *)error {
    self.allowFrames = NO;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (self.stopped || !self.captureToken || captureOwner != self.captureToken) return;
        self.recording = NO;
        captureOwner = nil;
        [self fail];
    });
}

- (void)startPresenting {
    // No OS recording or track is created before both people have accepted.
    if (![self openPeer]) return;
    self.presenting = YES;
    self.source = [VideoFactory() videoSourceForScreenCast:YES];
    [self.source adaptOutputFormatToWidth:1280 height:720 fps:15];
    self.capture = [[RTCVideoCapturer alloc] initWithDelegate:self.source];
    self.outgoing = [VideoFactory() videoTrackWithSource:self.source trackId:@"app-display"];
    RTCRtpTransceiverInit *options = [RTCRtpTransceiverInit new];
    options.direction = RTCRtpTransceiverDirectionSendOnly;
    options.streamIds = @[@"xass"];
    if (![self.peer addTransceiverWithTrack:self.outgoing init:options]) { [self fail]; return; }
    [self makeDescription:YES];
}

- (void)watchOffer:(NSString *)sdp {
    if (![self openPeer]) return;
    // The remote offer was validated as a single send-only video section.
    // No local track is ever installed by a receiver.
    [self applyRemote:sdp type:RTCSdpTypeOffer];
}

- (void)applyAnswer:(NSString *)sdp {
    if (self.stopped || !self.presenting || self.peer.signalingState != RTCSignalingStateHaveLocalOffer) return;
    [self applyRemote:sdp type:RTCSdpTypeAnswer];
}

- (void)applyRemote:(NSString *)sdp type:(RTCSdpType)type {
    RTCSessionDescription *remote = [[RTCSessionDescription alloc] initWithType:type sdp:sdp];
    __weak typeof(self) weak = self;
    [self.peer setRemoteDescription:remote completionHandler:^(NSError *error) {
        dispatch_async(dispatch_get_main_queue(), ^{
            XASSExchangeVideo *session = weak;
            if (!session || session.stopped) return;
            if (error || session.peer.transceivers.count != 1) { [session fail]; return; }
            if (type == RTCSdpTypeOffer) {
                RTCRtpTransceiver *transceiver = session.peer.transceivers.firstObject;
                NSError *directionError = nil;
                [transceiver setDirection:RTCRtpTransceiverDirectionRecvOnly error:&directionError];
                RTCMediaStreamTrack *track = transceiver.receiver.track;
                if (directionError || ![track isKindOfClass:RTCVideoTrack.class]) { [session fail]; return; }
                session.incoming = (RTCVideoTrack *)track;
                (void)session.surface;
                [session.incoming addRenderer:session.renderer];
                [session makeDescription:NO];
            }
        });
    }];
}

- (void)makeDescription:(BOOL)offer {
    __weak typeof(self) weak = self;
    RTCCreateSessionDescriptionCompletionHandler done = ^(RTCSessionDescription *description, NSError *error) {
        dispatch_async(dispatch_get_main_queue(), ^{
            XASSExchangeVideo *session = weak;
            if (!session || session.stopped) return;
            if (error || !description) { [session fail]; return; }
            [session setDescriptionAndGather:description];
        });
    };
    if (offer) [self.peer offerForConstraints:self.constraints completionHandler:done];
    else [self.peer answerForConstraints:self.constraints completionHandler:done];
}

- (void)setDescriptionAndGather:(RTCSessionDescription *)sdp {
    __weak typeof(self) weak = self;
    [self.peer setLocalDescription:sdp completionHandler:^(NSError *error) {
        dispatch_async(dispatch_get_main_queue(), ^{
            XASSExchangeVideo *session = weak;
            if (!session || session.stopped) return;
            if (error) { [session fail]; return; }
            session.gathering = YES;
            if (session.peer.iceGatheringState == RTCIceGatheringStateComplete) [session emitDescription];
            else dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3500 * NSEC_PER_MSEC),
                                dispatch_get_main_queue(), ^{ [weak emitDescription]; });
        });
    }];
}

- (void)emitDescription {
    if (!self.gathering || self.stopped) return;
    self.gathering = NO;
    NSString *sdp = self.peer.localDescription.sdp;
    if (![sdp containsString:@"a=candidate:"] || !self.signal) { [self fail]; return; }
    self.signal(self.presenting ? @"screen-offer" : @"screen-answer", sdp);
}

- (void)connected {
    if (self.stopped || !self.peer) return;
    if (!self.presenting) {
        if (self.stateChanged) self.stateChanged(@"watching");
        return;
    }
    // Ask the OS only while a confirmed viewer is actually connected.
    if (self.capturing) return;
    RPScreenRecorder *recorder = RPScreenRecorder.sharedRecorder;
    if (captureOwner || !recorder.available || recorder.recording ||
        UIApplication.sharedApplication.applicationState != UIApplicationStateActive) {
        [self fail]; return;
    }
    NSObject *token = [NSObject new];
    self.captureToken = token;
    captureOwner = token;
    recorder.delegate = self;
    recorder.microphoneEnabled = NO;
    recorder.cameraEnabled = NO;
    self.capturing = YES;
    if (self.stateChanged) self.stateChanged(@"permission");
    __weak typeof(self) weak = self;
    RTCVideoSource *source = self.source;
    RTCVideoCapturer *capture = self.capture;
    [recorder startCaptureWithHandler:^(CMSampleBufferRef sample, RPSampleBufferType type, NSError *error) {
        if (error) {
            dispatch_async(dispatch_get_main_queue(), ^{ [weak fail]; });
            return;
        }
        // Never forward app audio or microphone samples. The callback runs
        // on a capture queue; the privacy latch is cleared before teardown.
        if (type != RPSampleBufferTypeVideo || !weak.allowFrames || !CMSampleBufferDataIsReady(sample)) return;
        CVPixelBufferRef pixel = CMSampleBufferGetImageBuffer(sample);
        if (!pixel) return;
        CMTime stamp = CMSampleBufferGetPresentationTimeStamp(sample);
        if (!CMTIME_IS_NUMERIC(stamp)) return;
        NSNumber *orient = (__bridge NSNumber *)CMGetAttachment(sample, (__bridge CFStringRef)RPVideoSampleOrientationKey, NULL);
        RTCVideoRotation rotation = RTCVideoRotation_0;
        switch (orient.unsignedIntValue) {
            case kCGImagePropertyOrientationRight: rotation = RTCVideoRotation_90; break;
            case kCGImagePropertyOrientationDown: rotation = RTCVideoRotation_180; break;
            case kCGImagePropertyOrientationLeft: rotation = RTCVideoRotation_270; break;
            default: break;
        }
        RTCCVPixelBuffer *buffer = [[RTCCVPixelBuffer alloc] initWithPixelBuffer:pixel];
        RTCVideoFrame *frame = [[RTCVideoFrame alloc] initWithBuffer:buffer rotation:rotation
            timeStampNs:CMTimeConvertScale(stamp, 1000000000, kCMTimeRoundingMethod_Default).value];
        if (weak.allowFrames) [source capturer:capture didCaptureVideoFrame:frame];
    } completionHandler:^(NSError *error) {
        dispatch_async(dispatch_get_main_queue(), ^{
            XASSExchangeVideo *session = weak;
            if (captureOwner != token) return;
            if (!session || session.stopped) {
                if (error) captureOwner = nil;
                else stopOwnedCapture(token);
                return;
            }
            if (error) {
                captureOwner = nil;
                session.capturing = NO;
                [session fail]; return;
            }
            session.recording = YES;
            if (session.stateChanged) session.stateChanged(@"prepared");
        });
    }];
}

- (void)confirmFrames {
    if (self.stopped || !self.presenting || !self.recording || !RPScreenRecorder.sharedRecorder.recording ||
        UIApplication.sharedApplication.applicationState != UIApplicationStateActive ||
        self.peer.connectionState != RTCPeerConnectionStateConnected) { [self fail]; return; }
    self.allowFrames = YES;
    if (self.stateChanged) self.stateChanged(@"presenting");
}

- (void)stop {
    self.allowFrames = NO;
    if (self.stopped) return;
    self.stopped = YES;
    [NSNotificationCenter.defaultCenter removeObserver:self];
    if (self.captureToken && self.captureToken == captureOwner) {
        RPScreenRecorder.sharedRecorder.delegate = nil;
    }
    self.signal = nil;
    self.stateChanged = nil;
    self.outgoing.isEnabled = NO;
    if (self.recording) {
        self.recording = NO;
        stopOwnedCapture(self.captureToken);
    }
    if (self.renderer && self.incoming) [self.incoming removeRenderer:self.renderer];
    self.incoming = nil;
    self.peer.delegate = nil;
    [self.peer close];
    self.peer = nil;
    self.source = nil;
    self.capture = nil;
    self.outgoing = nil;
}

- (void)dealloc {
    _allowFrames = NO;
    if (_recording) {
        NSObject *token = _captureToken;
        dispatch_async(dispatch_get_main_queue(), ^{ stopOwnedCapture(token); });
    }
    [_peer close];
}

- (void)peerConnection:(RTCPeerConnection *)pc didChangeConnectionState:(RTCPeerConnectionState)state {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (self.peer != pc || self.stopped) return;
        if (state == RTCPeerConnectionStateConnected) [self connected];
        else if (state == RTCPeerConnectionStateFailed || state == RTCPeerConnectionStateDisconnected ||
                 state == RTCPeerConnectionStateClosed) [self fail];
    });
}

- (void)peerConnection:(RTCPeerConnection *)pc didChangeIceGatheringState:(RTCIceGatheringState)state {
    if (state == RTCIceGatheringStateComplete) {
        dispatch_async(dispatch_get_main_queue(), ^{ if (self.peer == pc) [self emitDescription]; });
    }
}
- (void)peerConnection:(RTCPeerConnection *)pc didChangeIceConnectionState:(RTCIceConnectionState)state {
    if (state == RTCIceConnectionStateClosed || state == RTCIceConnectionStateFailed ||
        state == RTCIceConnectionStateDisconnected)
        dispatch_async(dispatch_get_main_queue(), ^{ if (self.peer == pc) [self fail]; });
}
- (void)peerConnection:(RTCPeerConnection *)pc didOpenDataChannel:(RTCDataChannel *)channel {
    [channel close];
    dispatch_async(dispatch_get_main_queue(), ^{ if (self.peer == pc) [self fail]; });
}
- (void)peerConnection:(RTCPeerConnection *)pc didChangeSignalingState:(RTCSignalingState)state {}
- (void)peerConnection:(RTCPeerConnection *)pc didAddStream:(RTCMediaStream *)stream {}
- (void)peerConnection:(RTCPeerConnection *)pc didRemoveStream:(RTCMediaStream *)stream {}
- (void)peerConnectionShouldNegotiate:(RTCPeerConnection *)pc {}
- (void)peerConnection:(RTCPeerConnection *)pc didGenerateIceCandidate:(RTCIceCandidate *)candidate {}
- (void)peerConnection:(RTCPeerConnection *)pc didRemoveIceCandidates:(NSArray<RTCIceCandidate *> *)candidates {}
@end
