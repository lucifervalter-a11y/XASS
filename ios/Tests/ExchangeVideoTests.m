#import <XCTest/XCTest.h>
#import "../Sources/ExchangeVideo.h"
#import <WebRTC/WebRTC.h>
#import <WebRTC/RTCI420Buffer.h>

// Only the simulator target links this synthetic driver. Neither peer can
// reach the production implementation of -connected or start ReplayKit.
#if TARGET_OS_SIMULATOR
@interface XASSExchangeVideo (ExchangeVideoTesting)
- (void)connected;
- (RTCVideoSource *)source;
- (RTCVideoCapturer *)capture;
- (RTCVideoTrack *)incoming;
@end

@interface XASSVideoFixture : XASSExchangeVideo <RTCVideoRenderer>
@property(atomic) BOOL sawVideo;
@property(nonatomic) BOOL online;
- (BOOL)pushSample;
@end

@implementation XASSVideoFixture
- (void)connected {
    if (self.online) return;
    if (self.incoming) [self.incoming addRenderer:self];
    self.online = YES;
}
- (void)setSize:(CGSize)size {}
- (void)renderFrame:(RTCVideoFrame *)frame {
    if (!frame || frame.width < 64 || frame.height < 48) return;
    id<RTCI420Buffer> decoded = [frame.buffer toI420];
    if (!decoded || !decoded.dataY) return;
    int row = decoded.strideY * (decoded.height / 2);
    int left = decoded.dataY[row + decoded.width / 4];
    int right = decoded.dataY[row + decoded.width * 3 / 4];
    if (left > 160 && right < 90) self.sawVideo = YES;
}
- (BOOL)pushSample {
    if (!self.source || !self.capture) return NO;
    CVPixelBufferRef pixel = NULL;
    if (CVPixelBufferCreate(kCFAllocatorDefault, 320, 180,
            kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, NULL, &pixel) != kCVReturnSuccess) return NO;
    if (CVPixelBufferLockBaseAddress(pixel, 0) != kCVReturnSuccess) {
        CVPixelBufferRelease(pixel);
        return NO;
    }
    size_t stride = CVPixelBufferGetBytesPerRowOfPlane(pixel, 0);
    uint8_t *y = CVPixelBufferGetBaseAddressOfPlane(pixel, 0);
    for (int i = 0; i < 180; i++) {
        memset(y + i * stride, 210, 160);
        memset(y + i * stride + 160, 38, 160);
    }
    memset(CVPixelBufferGetBaseAddressOfPlane(pixel, 1), 128, CVPixelBufferGetBytesPerRowOfPlane(pixel, 1) * 90);
    CVPixelBufferUnlockBaseAddress(pixel, 0);
    RTCCVPixelBuffer *buffer = [[RTCCVPixelBuffer alloc] initWithPixelBuffer:pixel];
    CVPixelBufferRelease(pixel);
    RTCVideoFrame *sample = [[RTCVideoFrame alloc] initWithBuffer:buffer rotation:RTCVideoRotation_0
        timeStampNs:(int64_t)(NSProcessInfo.processInfo.systemUptime * NSEC_PER_SEC)];
    [self.source capturer:self.capture didCaptureVideoFrame:sample];
    return YES;
}
- (void)stop {
    if (self.incoming && self.online) [self.incoming removeRenderer:self];
    [super stop];
}
@end

@interface ExchangeVideoTests : XCTestCase
@end
@implementation ExchangeVideoTests
- (void)testSyntheticVideoWithoutCaptureDevices {
    XCTAssertTrue(NSThread.isMainThread);
    XASSVideoFixture *sender = [XASSVideoFixture new];
    XASSVideoFixture *viewer = [XASSVideoFixture new];
    __block BOOL failed = NO;
    __block BOOL offer = NO;
    __block BOOL answer = NO;
    __weak XASSVideoFixture *weakViewer = viewer, *weakSender = sender;
    sender.stateChanged = viewer.stateChanged = ^(NSString *state) { failed = YES; };
    sender.signal = ^(NSString *kind, NSString *sdp) {
        offer = [kind isEqualToString:@"screen-offer"] && [sdp containsString:@"a=sendonly"] &&
            [sdp containsString:@"m=video "] && ![sdp containsString:@"m=audio "] && ![sdp containsString:@"m=application "];
        if (!offer) { failed = YES; return; }
        [weakViewer watchOffer:sdp];
    };
    viewer.signal = ^(NSString *kind, NSString *sdp) {
        answer = [kind isEqualToString:@"screen-answer"] && [sdp containsString:@"a=recvonly"] &&
            [sdp containsString:@"m=video "] && ![sdp containsString:@"m=audio "] && ![sdp containsString:@"m=application "];
        if (!answer) { failed = YES; return; }
        [weakSender applyAnswer:sdp];
    };
    [sender startPresenting];
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:25];
    while (!failed && !viewer.sawVideo && deadline.timeIntervalSinceNow > 0) {
        if (sender.online && viewer.online && ![sender pushSample]) failed = YES;
        [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.1]];
    }
    XCTAssertTrue(offer);
    XCTAssertTrue(answer);
    XCTAssertTrue(sender.online && viewer.online);
    XCTAssertFalse(failed);
    XCTAssertTrue(viewer.sawVideo);
    [sender stop];
    [viewer stop];
    XCTAssertFalse([sender pushSample]);
    XCTAssertNil(viewer.incoming);
}
@end
#endif
