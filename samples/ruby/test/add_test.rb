require "minitest/autorun"
require_relative "../lib/add"

class AddTest < Minitest::Test
  def test_adds
    assert_equal 5, Sample.add(2, 3)
  end
end
