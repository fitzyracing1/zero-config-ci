import XCTest
@testable import Sample

final class AddTests: XCTestCase {
    func testDeliberatelyFailing() {
        XCTAssertEqual(add(2, 3), 6)
    }
}
